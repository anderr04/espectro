"""Separa canciones con el karaoke de Espectro y deja los audios para escucharlos,
con tiempos, memoria y uso de la gráfica. No toca los ajustes ni la caché de la app.

    .venv\\Scripts\\python tools\\probar_karaoke.py "uno.mp3" "dos.flac" "tres.m4a"

Opciones: --cpu (sin gráfica), --salida carpeta, --navegador (si no hay WebView2).
Sigue el mismo camino que la app: descodifica la ventana y separa un proceso aparte.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
import webbrowser

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app  # noqa: E402
import hardware  # noqa: E402
import karaoke  # noqa: E402

PAGE = """<!DOCTYPE html><meta charset="utf-8"><title>Prueba de karaoke</title>
<body style="background:#08081a;color:#d9dcff;font:14px 'Segoe UI',sans-serif;padding:20px"><p id="t">Empezando…</p>
<script src="/karaoke.js"></script><script>(async () => {
  const ids = %s, say = x => { document.querySelector('#t').textContent = x; };
  for (const [id, name] of ids) {
    const note = o => fetch('/prueba/' + id + '?' + new URLSearchParams(o));
    try {
      say('Abriendo ' + name);
      const t = performance.now(), pcm = await karaokeDecode(id), s = (performance.now() - t) / 1000;
      await note({ decode: s });
      const r = await fetch(`/karaoke/start/${id}?frames=${pcm.frames}`, { method: 'POST', body: pcm.body });
      if (!r.ok) throw new Error('el motor no acepta el audio (' + r.status + ')');
    } catch (e) { await note({ error: e.message }); }
    for (;;) {
      const r = await (await fetch('/prueba/' + id)).json();
      if (r.done) break;
      say(`Separando ${name}: ${Math.round(100 * r.progress)} %%`);
      await new Promise(ok => setTimeout(ok, 300));
    }
  }
  say('Terminado'); fetch('/prueba/fin');
})();</script>"""


def gpu_now():
    """(uso %, MB ocupados) de la gráfica NVIDIA, o None."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return tuple(int(v) for v in out.splitlines()[0].split(","))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


class Meter(threading.Thread):
    """Mide el proceso que separa mientras vive."""

    def __init__(self, k):
        super().__init__(daemon=True)
        self.k, self.on = k, True
        self.ram = self.cpu = self.gpu_mem = 0
        self.gpu, self.base = [], gpu_now()

    def run(self):
        import psutil
        while self.on:
            j = self.k.job
            try:
                p = psutil.Process(j.proc.pid)
                m, t = p.memory_info(), p.cpu_times()
                self.ram = max(self.ram, getattr(m, "peak_wset", m.rss))
                self.cpu = t.user + t.system
            except (AttributeError, psutil.Error):
                pass
            if self.base and j:
                g = gpu_now()
                if g:
                    self.gpu.append(g[0])
                    self.gpu_mem = max(self.gpu_mem, g[1] - self.base[1])
            time.sleep(0.1)


def write(path, x):
    with wave.open(path, "wb") as f:
        f.setparams((2, 2, karaoke.SR, 0, "NONE", ""))
        f.writeframes(np.clip(np.rint(x * 32767), -32768, 32767).T.astype("<i2").tobytes())


def export(folder, wav, meta, pcm):
    """base.wav, voz.wav y mezcla.wav a su volumen real, y cuánto se aparta la mezcla del original."""
    with wave.open(wav, "rb") as f:
        q = np.frombuffer(f.readframes(f.getnframes()), "<i2").reshape(-1, 4).T.astype(np.float32) / 32767
    os.makedirs(folder, exist_ok=True)
    x, mix = np.fromfile(pcm, np.float32).reshape(2, -1), (q[:2] + q[2:]) / meta["gain"]
    for name, y in (("base", q[:2] / meta["gain"]), ("voz", q[2:] / meta["gain"]), ("mezcla", mix)):
        write(os.path.join(folder, name + ".wav"), y * min(1.0, 0.999 / max(float(np.abs(y).max()), 1e-9)))
    err = float(np.abs(mix - x).max())
    return err, err <= 0.51 / 32767 / meta["gain"] + 1e-6


def check_models():
    long, weights = (hardware.resource("models", n) for n in ("htdemucs_7.8.onnx", "htdemucs.bin"))
    for f in (long, weights):
        if not os.path.exists(f):
            sys.exit(f"Falta {f}")
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.log_severity_level = 3
    want = ort.InferenceSession(long, so, providers=["CPUExecutionProvider"]).get_modelmeta().custom_metadata_map.get("pesos")
    with open(weights, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != want:
            sys.exit("htdemucs.bin no es el que corresponde a htdemucs_7.8.onnx: vuelve a generar models\\ "
                     "con tools\\export_model.py")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("canciones", nargs="+")
    ap.add_argument("--salida", default="karaoke_prueba")
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--navegador", action="store_true")
    ap.add_argument("--sin-ventana", action="store_true", help="solo escribe la dirección")
    args = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")         # títulos que la consola no sepa escribir
    songs = [os.path.abspath(p) for p in args.canciones]
    for p in songs:
        if not (os.path.isfile(p) and app.player.is_audio(p)):
            sys.exit(f"No es un archivo de música: {p}")
    check_models()

    tmp = tempfile.mkdtemp(prefix="karaoke-")
    k = app.KARAOKE
    k.cache, k.force = karaoke.Cache(os.path.join(tmp, "c")), "cpu" if args.cpu else None
    ids = [(app.LIB._id(p), os.path.splitext(os.path.basename(p))[0]) for p in songs]
    notes, done, fin, start = {i: {} for i, _ in ids}, set(), threading.Event(), k.start

    def keep(song, pcm, frames, epoch):             # copia para comparar después
        shutil.copy(pcm, os.path.join(tmp, "x.pcm"))
        notes[song].update(seconds=frames / karaoke.SR, t0=time.monotonic(), meter=Meter(k))
        notes[song]["meter"].start()
        return start(song, pcm, frames, epoch)
    k.start = keep

    class Handler(app.QuietHandler):
        def do_GET(self):
            what, _, key = self.path.lstrip("/").partition("/")
            if what != "prueba":
                return super().do_GET()
            if not self.local():
                return self.send_error(403)
            if not key:
                return self.reply((PAGE % json.dumps(ids)).encode(), "text/html; charset=utf-8")
            key, _, query = key.partition("?")
            if key == "fin":
                fin.set()
            elif query:
                notes[key].update({a: b[0] for a, b in karaoke.parse_qs(query).items()})
            j = k.job
            return self.reply(json.dumps({"done": key in done, "progress": j.progress if j else 0}).encode())

    app.QuietHandler = Handler
    app.start_http()
    report = []

    def work():
        for n, (song, name) in enumerate(ids, 1):
            while "error" not in notes[song] and k.state(song)["state"] in ("none", "preparando", "separando"):
                time.sleep(0.05)
            o, s = notes[song], k.state(song)
            if s["state"] != "ready":
                print(f"\n{n}. {name}\n   ERROR: {o.get('error') or s.get('error')}", flush=True)
                report.append({"cancion": name, "error": o.get("error") or s.get("error")})
                done.add(song)
                continue
            m, total, meta = o["meter"], time.monotonic() - o["t0"], s["meta"]
            m.on = False
            m.join(6)
            folder = os.path.join(args.salida, f"{n} - " + re.sub(r'[<>:"/\\|?*]', "_", name)[:60].strip())
            err, exact = export(folder, k.cache.file(k.cache.key(k.lib.path(song))), meta, os.path.join(tmp, "x.pcm"))
            r = {"cancion": name, "duracion_s": round(o["seconds"], 1), "motor": f"{meta['engine']} · {meta['device']}",
                 "avisos": s["warn"], "abrir_s": round(float(o["decode"]), 1), "elegir_motor_s": meta["load_s"],
                 "separar_s": meta["separate_s"], "total_s": round(float(o["decode"]) + total, 1),
                 "ram_pico_mb": m.ram >> 20, "cpu_media_pct": round(100 * m.cpu / max(total, 0.1) / (os.cpu_count() or 1)),
                 "gpu_media_pct": round(sum(m.gpu) / len(m.gpu)) if m.gpu else None,
                 "gpu_max_pct": max(m.gpu, default=None), "gpu_mem_extra_mb": m.gpu_mem if m.gpu else None,
                 "ganancia": round(meta["gain"], 4), "pico_base": round(meta["peak_base"], 3),
                 "pico_mezcla": round(meta["peak_mix"], 3), "error_100": err, "exacta_al_100": exact}
            report.append(r)
            gpu = (f"gráfica {r['gpu_media_pct']} % de media (máx. {r['gpu_max_pct']} %), +{r['gpu_mem_extra_mb']} MB"
                   if m.gpu else "gráfica sin medir (solo sé leer NVIDIA)")
            print(f"\n{n}. {name} ({o['seconds']:.0f} s)\n   motor {r['motor']}" + (f" — {s['warn']}" if s["warn"] else "") +
                  f"\n   total {r['total_s']} s = abrir {r['abrir_s']} + elegir motor {r['elegir_motor_s']} + separar "
                  f"{r['separar_s']} ({o['seconds'] / max(meta['separate_s'], 0.01):.1f}× tiempo real)"
                  f"\n   memoria {r['ram_pico_mb']} MB, procesador {r['cpu_media_pct']} %, {gpu}"
                  f"\n   al 100 % es la canción original: {'sí' if exact else 'NO'} (diferencia máxima {err:.1e})"
                  f"\n   {os.path.abspath(folder)}", flush=True)
            done.add(song)
        fin.wait(10)
        os.makedirs(args.salida, exist_ok=True)
        with open(os.path.join(args.salida, "informe.json"), "w", encoding="utf-8") as f:
            json.dump({"graficas": [g["name"] for g in hardware.gpus()], "procesador": os.environ.get("PROCESSOR_IDENTIFIER", ""),
                       "canciones": report}, f, ensure_ascii=False, indent=1)
        k.close()
        shutil.rmtree(tmp, ignore_errors=True)
        print("\nInforme:", os.path.abspath(os.path.join(args.salida, "informe.json")), flush=True)

    url = f"http://127.0.0.1:{app.NET['http']}/prueba"
    t = threading.Thread(target=work, daemon=True)
    t.start()
    print("Gráficas:", ", ".join(g["name"] for g in hardware.gpus()) or "ninguna", flush=True)
    if args.sin_ventana:
        print(url, flush=True)
    elif args.navegador:
        webbrowser.open(url)
    else:
        try:
            import webview
            win = webview.create_window("Prueba de karaoke", url, width=460, height=160)
            threading.Thread(target=lambda: (t.join(), win.destroy()), daemon=True).start()
            webview.start(gui="edgechromium")
        except Exception as e:  # noqa: BLE001
            print("sin ventana propia, uso el navegador:", e, flush=True)
            webbrowser.open(url)
    t.join()


if __name__ == "__main__":
    main()
