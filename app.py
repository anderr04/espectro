"""Espectro — visualizador de la música que suena en el PC.

App de escritorio: ventana nativa (WebView2) que pinta en la GPU, captura de
la salida de audio de Windows (WASAPI loopback) y separación de stems con
HTDemucs en un proceso aparte (stems.py).

Uso (igual con Espectro.exe):
    python app.py              # la app normal
    python app.py tema.mp3     # la abre y reproduce ese archivo (o carpeta)
    python app.py --demo       # música sintética de prueba
    python app.py --file x.wav # reproduce un .wav en bucle (pruebas)
    python app.py --browser    # en una ventana de Chrome/Edge en vez de nativa
    python app.py --headless   # solo el motor (muestra la dirección en consola)
    python app.py --no-stems   # sin IA
    python app.py --selftest informe.json   # comprueba el equipo y sale
"""

import argparse
import asyncio
import functools
import http.server
import json
import multiprocessing as mp
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import wave
import webbrowser

import numpy as np

import hardware
import karaoke
import player

VERSION = "1.1.2"
APP_ID = "anderr04.Espectro"          # el mismo que pone el instalador en los accesos
WEB = hardware.resource("web")
ICON = hardware.resource("espectro.ico")
HTTP_PORT = 8765                      # si está ocupado se usa otro libre
NET = {"http": 0, "ws": 0}
HUB = []
LIB = player.Library()
TOKEN = secrets.token_urlsafe(24)     # solo quien lea nuestra carpeta puede mandarnos abrir algo
WINDOW = []
CHILDREN = []                         # procesos a cerrar al salir


def shutdown():
    KARAOKE.close()
    for p in CHILDREN:
        try:
            p.terminate()
        except Exception:
            pass
    os._exit(0)


def url():
    return f"http://127.0.0.1:{NET['http']}/?ws={NET['ws']}&v={VERSION}"


def log(*a):
    if sys.stdout:
        try:
            print(*a, flush=True)
        except (OSError, ValueError, UnicodeError):
            pass


def setup_log():
    """El .exe no tiene consola: todo va a un registro."""
    if sys.stdout is None or sys.stderr is None:
        try:
            os.makedirs(hardware.DATA, exist_ok=True)
            child = any("multiprocessing-fork" in a for a in sys.argv)
            name = "ia.log" if child else "espectro.log"
            path = os.path.join(hardware.DATA, name)
            big = os.path.exists(path) and os.path.getsize(path) > 200_000
            f = open(path, "w" if big else "a", encoding="utf-8", buffering=1)
        except OSError:
            f = open(os.devnull, "w")
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f


def boost_process():
    """Prioridad alta y temporizador de 1 ms: menos jitter en todo."""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.SetPriorityClass(k.GetCurrentProcess(), 0x80)       # HIGH_PRIORITY_CLASS
        ctypes.windll.winmm.timeBeginPeriod(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


class Hub:
    """Reparte audio y mensajes a las ventanas. Todo lo que toca clientes
    corre en el hilo del event loop."""

    def __init__(self, loop, ring):
        self.loop = loop
        self.ring = ring
        self.queues = {}
        self.hidden = {}
        self.info = {"rate": 48000, "device": "—", "stems": {"state": "apagado"}}
        self.last_data = time.monotonic()
        self.ever_connected = False
        self.last_client_seen = time.monotonic()
        self.rest = False                     # el karaoke pide que la IA en vivo descanse
        ring.ctl[1] = 48000

    @property
    def count(self):
        return int(self.ring.ctl[0])

    def push_threadsafe(self, stereo):
        self.loop.call_soon_threadsafe(self.push, stereo)

    def push(self, stereo):
        """stereo: float32 intercalado L,R,L,R…"""
        self.last_data = time.monotonic()
        self.ring.write(stereo.reshape(-1, 2))
        if self.queues:
            self._broadcast(np.ascontiguousarray(stereo, dtype=np.float32).tobytes())

    def _broadcast(self, msg):
        for q in self.queues.values():
            if q.qsize() < 400:
                q.put_nowait(msg)

    def send_json(self, obj):
        self._broadcast(json.dumps(obj, separators=(",", ":")))

    def set_info(self, **kw):
        if "rate" in kw:
            self.ring.ctl[1] = kw["rate"]
        self.info.update(kw)
        self.send_json({"type": "info", "pos": self.count, **self.info})

    def command(self, ws, msg):
        """Mensajes de la ventana: modo de la IA, visibilidad y fps."""
        from stems import MODES
        if msg.get("mode") in MODES:
            self.ring.ctl[3] = MODES.index(msg["mode"])
            hardware.save_config(mode=msg["mode"])
        if "hidden" in msg:
            self.hidden[ws] = bool(msg["hidden"])
        if msg.get("slow") and not KARAOKE.busy:     # si va lento por el karaoke, no cuenta
            self.ring.ctl[4] = 1
        if "volume" in msg:
            hardware.save_config(volume=min(1.0, max(0.0, float(msg["volume"]))))
        if "title" in msg and WINDOW:
            WINDOW[0].set_title(str(msg["title"])[:200] or "Espectro")
        if msg.get("pick") and WINDOW:
            threading.Thread(target=pick_files, daemon=True).start()
        self.refresh()

    def playlist(self):
        """Manda la lista a las ventanas; solo una (la última) empieza a sonar."""
        for q in list(self.queues.values())[::-1]:
            q.put_nowait(json.dumps(LIB.message(take=True)))

    def refresh(self):
        # minimizada o preparando un karaoke: la IA descansa
        self.ring.ctl[2] = int(self.rest or (bool(self.queues) and all(self.hidden.get(w) for w in self.queues)))

    def set_rest(self, on):
        self.rest = on
        self.refresh()

    def recalibrate(self):
        """El retraso de las pistas solo crece: si el karaoke lo ha subido, que
        las ventanas lo vuelvan a medir como al arrancar."""
        if self.info["stems"].get("state") == "ready":
            for st in ({"state": "recalibrando…"}, self.info["stems"]):
                self.send_json({"type": "info", "stems": st, "device": self.info["device"]})

    def set_stems(self, st):
        self.info["stems"] = st
        self.send_json({"type": "info", "stems": st, "device": self.info["device"]})


def on_hub(method, *a):
    """Llama a un método del Hub desde otro hilo."""
    if HUB:
        try:
            HUB[0].loop.call_soon_threadsafe(getattr(HUB[0], method), *a)
        except RuntimeError:                  # cerrando
            pass


KARAOKE = karaoke.Karaoke(
    LIB, live=lambda: HUB[0].info["stems"] if HUB else {},
    rest=lambda on: on_hub("set_rest", on), after=lambda: on_hub("recalibrate"),
    relaunch=lambda: [p.terminate() for p in CHILDREN])


# ---------------------------------------------------------------- captura

def to_stereo(buf, channels):
    data = np.frombuffer(buf, dtype=np.float32)
    if channels == 1:
        return np.repeat(data, 2)
    return data.reshape(-1, channels)[:, :2].reshape(-1)


def default_output_name(pa):
    q = pa.PyAudio()
    try:
        w = q.get_host_api_info_by_type(pa.paWASAPI)
        return q.get_device_info_by_index(w["defaultOutputDevice"])["name"]
    finally:
        q.terminate()


def loopback_thread(hub, stop):
    import pyaudiowpatch as pa

    while not stop.is_set():
        p = pa.PyAudio()
        stream = mute = None
        try:
            wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
            out = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
            dev = out if out.get("isLoopbackDevice") else None
            if dev is None:
                for lb in p.get_loopback_device_info_generator():
                    if out["name"] in lb["name"]:
                        dev = lb
                        break
            if dev is None:
                raise RuntimeError("No encuentro el loopback de " + out["name"])
            channels = max(1, int(dev["maxInputChannels"]))
            rate = int(dev["defaultSampleRate"])

            def cb(in_data, frame_count, time_info, status):
                hub.push_threadsafe(to_stereo(in_data, channels))
                return (None, pa.paContinue)

            name = out["name"]
            ev = threading.Event()
            hub.loop.call_soon_threadsafe(lambda: (hub.set_info(rate=rate, device=name), ev.set()))
            ev.wait(5)
            stream = p.open(format=pa.paFloat32, channels=channels, rate=rate,
                            input=True, input_device_index=dev["index"],
                            frames_per_buffer=round(rate / 100), stream_callback=cb)
            # Un stream mudo en la misma salida hace que WASAPI entregue audio
            # sin cortes aunque no suene nada: línea de tiempo siempre continua.
            try:
                def zeros(_i, n, _t, _s):
                    return (bytes(n * 4 * int(out["maxOutputChannels"])), pa.paContinue)
                mute = p.open(format=pa.paFloat32, channels=int(out["maxOutputChannels"]),
                              rate=rate, output=True, output_device_index=out["index"],
                              stream_callback=zeros)
            except Exception as e:  # noqa: BLE001
                log("sin stream mudo:", e)
            log(f"Capturando: {name} @ {rate} Hz")
            while not stop.is_set() and stream.is_active():
                time.sleep(3.0)
                try:
                    now = default_output_name(pa)
                except Exception:
                    now = name
                if now != name:
                    log("Salida cambiada ->", now)
                    break
        except Exception as e:  # noqa: BLE001
            log("Error de captura:", e)
            time.sleep(2)
        finally:
            try:
                for s in (mute, stream):
                    if s is not None:
                        s.stop_stream()
                        s.close()
            except Exception:
                pass
            p.terminate()


def read_wav(path):
    with wave.open(path, "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise SystemExit("Solo WAV de 16 o 32 bits")
    data = data.reshape(-1, ch)
    if ch == 1:
        data = np.repeat(data, 2, axis=1)
    return np.ascontiguousarray(data[:, :2]), rate


async def loop_source(hub, data, rate, name):
    hub.set_info(rate=rate, device=name)
    chunk = round(rate / 100)
    pos, t0, sent = 0, time.perf_counter(), 0
    while True:
        target = int((time.perf_counter() - t0) * rate)
        while sent + chunk <= target:
            if pos + chunk > len(data):
                pos = 0
            hub.push(data[pos:pos + chunk].reshape(-1))
            pos += chunk
            sent += chunk
        await asyncio.sleep(0.002)


def demo_audio(rate=48000):
    """Ocho compases sintéticos: bombo, caja, charles, bajo, acordes y "voz"."""
    beat = int(rate * 60 / 118)
    n = beat * 32
    t = np.arange(n) / rate
    rng = np.random.default_rng(4)
    out = np.zeros((n, 2))

    def add(start, sig, pan=0.0, gain=1.0):
        e = min(n, start + len(sig))
        out[start:e, 0] += sig[:e - start] * gain * np.sqrt((1 - pan) / 2)
        out[start:e, 1] += sig[:e - start] * gain * np.sqrt((1 + pan) / 2)

    tk = np.arange(int(rate * 0.35)) / rate
    kick = np.sin(2 * np.pi * (48 * tk + 9 * (1 - np.exp(-tk * 32)))) * np.exp(-tk * 11)
    noise = rng.normal(0, 1, len(tk))
    snare = (noise * 0.5 + np.sin(2 * np.pi * 190 * tk)) * np.exp(-tk * 19)
    hat = np.diff(noise, prepend=0) * np.exp(-tk * 70)
    roots = [55.0, 43.65, 65.41, 49.0]
    tune = [0, 3, 7, 10, 7, 12, 10, 7, 5, 3, 0, 3, 7, 5, 3, 0]
    for b in range(32):
        add(b * beat, kick, 0, 0.75)
        if b % 2:
            add(b * beat, snare, 0.05, 0.3)
        for h in range(4):
            add(b * beat + h * beat // 4, hat, 0.5 * (-1) ** h, 0.10 if h % 2 else 0.16)
        f = roots[b // 8]
        tb = np.arange(beat // 2) / rate
        env = np.minimum(1, tb * 200) * np.exp(-tb * 5)
        for h in range(2):
            x = 2 * np.pi * f * (1 + h * (b % 4 == 3)) * tb
            add(b * beat + h * beat // 2, (np.sin(x) + 0.4 * np.sin(2 * x) + 0.2 * np.sin(3 * x)) * env, 0, 0.42)
    for i, f in enumerate(roots):
        s = slice(i * 8 * beat, (i + 1) * 8 * beat)
        for j, r in enumerate((4, 4.757, 6, 8)):
            for side in (0, 1):
                w = t[s] * f * r * (1 + 0.003 * (side - 0.5))
                out[s, side] += 0.035 * sum(np.sin(2 * np.pi * w * k) / k for k in range(1, 7)) * (
                    0.65 + 0.35 * np.sin(2 * np.pi * t[s] * 0.25 + j))
    for i in range(32):
        tv = np.arange(int(beat * 0.92)) / rate
        f = 220 * 2 ** (tune[i % 16] / 12)
        ph = 2 * np.pi * f * tv + 0.35 * np.sin(2 * np.pi * 5.5 * tv)
        sig = sum(np.sin(ph * k) * (np.exp(-((f * k - 750) / 260) ** 2) + 0.6 * np.exp(
            -((f * k - 1250) / 300) ** 2) + 0.25 * np.exp(-((f * k - 2800) / 500) ** 2)) for k in range(1, 18))
        add(i * beat, sig * np.minimum(1, tv * 25) * np.minimum(1, (tv[-1] - tv) * 18), 0, 0.22)
    return np.tanh(out * 0.9).astype(np.float32), rate


async def silence_filler(hub):
    """WASAPI no manda nada cuando no suena nada. Si pasan 150 ms sin datos
    rellenamos exactamente el hueco con silencio para que el tiempo siga
    corriendo. El umbral es alto a propósito: un paquete que solo llega
    tarde no debe meter silencio falso (eso desplazaría la línea de tiempo)."""
    silent, mark = False, None
    while True:
        await asyncio.sleep(0.01)
        gap = time.monotonic() - hub.last_data
        if gap > (0.008 if silent else 0.15):
            silent = True
            n = int(hub.info["rate"] * gap)
            hub.push(np.zeros(n * 2, dtype=np.float32))
            mark = hub.last_data
        elif hub.last_data != mark:
            silent = False


def stems_process(hub, ring):
    """Lanza el proceso de IA, pasa sus resultados a las ventanas y, si se cae
    (un driver que peta, p. ej.), lo relanza: no repetirá el motor culpable."""
    from stems import worker
    ctx = mp.get_context("spawn")
    for attempt in range(5):
        out_q, stop_evt = ctx.Queue(), ctx.Event()
        proc = ctx.Process(target=worker, args=(ring.name, out_q, stop_evt), daemon=True)
        proc.start()
        CHILDREN[:] = [proc]
        born = time.monotonic()
        stems_pump(hub, out_q, proc)
        if proc.exitcode == 0:
            return
        log("La IA se ha cerrado con código", proc.exitcode)
        hub.loop.call_soon_threadsafe(hub.set_stems, {"state": "reiniciando…"})
        if time.monotonic() - born < 300:
            time.sleep(1)
    hub.loop.call_soon_threadsafe(hub.set_stems, {"state": "no disponible"})


def stems_pump(hub, out_q, proc):
    while True:
        try:
            msg = out_q.get(timeout=1)
        except queue.Empty:
            if proc.is_alive():
                continue
            return
        except (EOFError, OSError):
            return
        if msg.get("type") == "stemstate":
            st = {k: v for k, v in msg.items() if k != "type"}
            hub.loop.call_soon_threadsafe(hub.set_stems, st)
            log("IA:", st)
        else:
            hub.loop.call_soon_threadsafe(hub.send_json, msg)


# ---------------------------------------------------------------- servidor

class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def local(self):
        # otro nombre que apunte a 127.0.0.1 (DNS rebinding) no vale
        return self.headers.get("Host") == f"127.0.0.1:{NET['http']}"

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        what, _, key = self.path.lstrip("/").partition("/")
        if what == "karaoke":
            return KARAOKE.http(self, f"http://127.0.0.1:{NET['http']}")
        if what not in ("media", "tags", "cover"):
            return super().do_GET()
        path = LIB.path(key) if self.local() else None
        if path is None:
            return self.send_error(404)
        if what == "media":
            return player.send_file(self, path)
        if what == "tags":
            return self.reply(json.dumps(player.tags(path)).encode())
        art = player.cover(path)
        return self.reply(art[1], art[0]) if art else self.send_error(404)

    def do_POST(self):
        """Otra copia de Espectro nos pasa archivos (doble clic en el Explorador)."""
        if self.path.startswith("/karaoke/"):
            return KARAOKE.http(self, f"http://127.0.0.1:{NET['http']}")
        n = int(self.headers.get("Content-Length") or 0)
        if (self.path != "/open" or not self.local() or not 0 < n < 1 << 20
                or not secrets.compare_digest(self.headers.get("X-Espectro", ""), TOKEN)):
            return self.send_error(403)
        paths = json.loads(self.rfile.read(n))
        open_files(paths)
        return self.reply(json.dumps({"window": focus()}).encode())

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()


def open_files(paths):
    if paths and LIB.open([str(p) for p in paths]) and HUB:
        HUB[0].loop.call_soon_threadsafe(HUB[0].playlist)


def pick_files():
    import webview
    exts = ";".join("*" + e for e in player.TYPES)
    try:
        got = WINDOW[0].create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                           file_types=(f"Audio ({exts})",))
        open_files(got or [])
    except Exception as e:  # noqa: BLE001
        log("abrir:", e)


def focus():
    """Trae la ventana delante. False si no hay ventana propia."""
    if not WINDOW:
        return False
    try:
        import ctypes
        u = ctypes.windll.user32
        hwnd = ctypes.c_void_p(WINDOW[0].native.Handle.ToInt64())
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)                          # SW_RESTORE
        u.SetForegroundWindow(hwnd)
    except Exception as e:  # noqa: BLE001
        log("foco:", e)
    return True


def start_http():
    handler = functools.partial(QuietHandler, directory=WEB)
    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = False         # en Windows dejaría colarse a dos
        daemon_threads = True
    try:
        srv = Server(("127.0.0.1", HTTP_PORT), handler)
    except OSError:
        srv = Server(("127.0.0.1", 0), handler)
    NET["http"] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()


async def engine(args, ready, stop):
    from websockets.asyncio.server import serve
    from stems import MODES, SharedRing

    ring = SharedRing()
    mode = hardware.load_config().get("mode", "auto")
    ring.ctl[3] = MODES.index(mode) if mode in MODES else 0
    hub = Hub(asyncio.get_running_loop(), ring)
    HUB.append(hub)

    async def handler(ws):
        q = asyncio.Queue()
        q.put_nowait(json.dumps({"type": "info", "pos": hub.count, **hub.info,
                                 "volume": hardware.load_config().get("volume", 0.8),
                                 "native": bool(WINDOW)}))
        if LIB.items:
            q.put_nowait(json.dumps(LIB.message(take=True)))
        hub.queues[ws] = q
        hub.ever_connected = True
        hub.refresh()

        async def receive():
            async for raw in ws:
                try:
                    hub.command(ws, json.loads(raw))
                except (ValueError, AttributeError, TypeError):
                    pass
        rx = asyncio.create_task(receive())
        try:
            while True:
                await ws.send(await q.get())
        except Exception:
            pass
        finally:
            rx.cancel()
            hub.queues.pop(ws, None)
            hub.hidden.pop(ws, None)
            hub.refresh()

    start_http()
    # Solo se acepta a nuestra ventana: si no, cualquier web abierta en el
    # navegador podría conectarse aquí y escuchar lo que suena en el PC.
    origin = f"http://127.0.0.1:{NET['http']}"
    async with serve(handler, "127.0.0.1", 0, max_size=1 << 16, compression=None,
                     origins=[origin]) as server:
        NET["ws"] = server.sockets[0].getsockname()[1]
        tasks = [asyncio.create_task(silence_filler(hub))]
        if args.file:
            tasks.append(asyncio.create_task(loop_source(
                hub, *read_wav(args.file), "Archivo: " + os.path.basename(args.file))))
        elif args.demo:
            tasks.append(asyncio.create_task(loop_source(hub, *demo_audio(), "Demo")))
        else:
            threading.Thread(target=loopback_thread, args=(hub, stop), daemon=True).start()
        if not args.no_stems:
            threading.Thread(target=stems_process, args=(hub, ring), daemon=True).start()
        if args.browser:
            tasks.append(asyncio.create_task(auto_exit(hub)))
        log(f"Espectro {VERSION}, motor listo en {url()}")
        ready.set()
        await asyncio.gather(*tasks)


async def auto_exit(hub):
    """Modo navegador: al cerrar la ventana se cierra el proceso."""
    while True:
        await asyncio.sleep(1)
        if hub.queues:
            hub.last_client_seen = time.monotonic()
        elif hub.ever_connected and time.monotonic() - hub.last_client_seen > 6:
            shutdown()


def open_browser_window():
    cands = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        shutil.which("chrome") or "", shutil.which("msedge") or "",
    ]
    for exe in cands:
        if exe and os.path.exists(exe):
            subprocess.Popen([exe, f"--app={url()}", "--window-size=1500,900"])
            return
    webbrowser.open(url())


def native_window():
    """Ventana nativa con WebView2 (Chromium de Windows, con GPU)."""
    # Que no frene la animación cuando la ventana no tiene el foco
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join([
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
        "--ignore-gpu-blocklist",
        "--enable-gpu-rasterization",
        "--enable-zero-copy",
        "--autoplay-policy=no-user-gesture-required",
        os.environ.get("ESPECTRO_ARGS", ""),       # p. ej. depuración
    ])
    import webview

    win = webview.create_window("Espectro", url(), width=1500, height=900,
                                min_size=(900, 560), background_color="#05050f")
    WINDOW[:] = [win]

    def dropped(e):
        files = (e.get("dataTransfer") or {}).get("files") or []
        open_files([f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")])

    def accept_drops():
        from webview.dom import DOMEventHandler
        win.dom.document.events.drop += DOMEventHandler(dropped, True, True)

    win.events.loaded += accept_drops

    def set_icon():
        try:
            import clr  # noqa: F401  (pythonnet, ya lo trae pywebview)
            from System.Drawing import Icon  # type: ignore
            from System import Action  # type: ignore
            if os.path.exists(ICON):
                form = win.native
                form.Invoke(Action(lambda: setattr(form, "Icon", Icon(ICON))))
        except Exception as e:  # noqa: BLE001
            log("icono:", e)

    win.events.shown += set_icon
    webview.start(gui="edgechromium", debug=False)


def check_player(origin):
    """Abre un WAV como lo haría el Explorador y lo pide como lo haría la ventana."""
    import tempfile
    import urllib.error
    import urllib.request
    net = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "Prueba ñ 2.wav")
        with wave.open(f, "wb") as w:
            w.setparams((1, 2, 8000, 0, "NONE", ""))
            w.writeframes(bytes(range(256)) * 20)
        shutil.copy(f, os.path.join(d, "Prueba ñ 10.wav"))

        def post(token):
            return net.open(urllib.request.Request(origin + "/open", json.dumps([f]).encode(),
                                                   {"X-Espectro": token}), timeout=5).read()
        try:
            post("falso")
            return "acepta órdenes ajenas"
        except urllib.error.HTTPError:
            pass
        post(TOKEN)
        items = LIB.message(False)["items"]
        if [n for _, n in items] != ["Prueba ñ 2", "Prueba ñ 10"]:
            return f"lista incorrecta: {items}"
        r = net.open(urllib.request.Request(f"{origin}/media/{items[0][0]}", headers={"Range": "bytes=100-199"}), timeout=5)
        with open(f, "rb") as fh:
            good = r.status == 206 and r.read() == fh.read()[100:200]
        title = json.loads(net.open(f"{origin}/tags/{items[0][0]}", timeout=5).read())["title"]
        return "ok" if good and title == "Prueba ñ 2" else f"envío incorrecto: {r.status} {title}"


def selftest(report):
    """Arranca todo sin ventana, se conecta como lo haría ella y apunta qué
    motor de IA toca, con qué retraso y si llegan datos."""
    from websockets.sync.client import connect
    origin = f"http://127.0.0.1:{NET['http']}"
    res = {"version": VERSION, "gpus": hardware.gpus(), "audio": 0, "stems": 0, "ok": False}
    try:
        connect(f"ws://127.0.0.1:{NET['ws']}", origin="https://example.com").close()
        res["origen_ajeno"] = "aceptado"
    except Exception:  # noqa: BLE001
        res["origen_ajeno"] = "rechazado"
    try:                                  # ¿carga OpenVINO y entiende el modelo?
        import openvino as ov
        core = ov.Core()
        core.read_model(hardware.resource("models", "htdemucs_1.5.onnx"))
        res["openvino"] = list(core.available_devices)
    except Exception as e:  # noqa: BLE001
        res["openvino"] = "error: " + str(e)[:300]
    res["reproductor"] = check_player(origin)
    levels, worst, t0, ready = [], 0.0, time.monotonic(), None
    with connect(f"ws://127.0.0.1:{NET['ws']}", origin=origin, max_size=None) as ws:
        pos = rate = head = None
        while time.monotonic() - t0 < 90 and (ready is None or time.monotonic() - ready < 12):
            try:
                m = ws.recv(timeout=5)
            except TimeoutError:
                break
            if isinstance(m, bytes):
                res["audio"] += 1
                pos = pos + len(m) // 8 if pos is not None else None
                continue
            m = json.loads(m)
            if m["type"] == "info":
                if "pos" in m:
                    pos, rate = m["pos"], m["rate"]
                res["ia"] = m.get("stems", res.get("ia"))
                if res["ia"].get("state") == "ready":
                    ready = ready or time.monotonic()
            elif m["type"] == "stems":
                if head is not None and res["stems"] > 5:
                    worst = max(worst, pos / rate - head / 200)
                head = m["k0"] + len(m["v"]) // 4
                res["stems"] += 1
                levels.append(np.array(m["v"]).reshape(-1, 4))
    # al final: a la vez falsearía la medida de la IA en vivo
    res["karaoke"] = karaoke.check(demo_audio(karaoke.SR)[0][:12 * karaoke.SR].T)
    if levels:
        v = np.concatenate(levels)
        res["niveles"] = dict(zip(("voz", "bateria", "bajo", "otros"), np.round(v.mean(0), 4).tolist()))
        res["ok"] = bool(v.mean(0).max() > 0.005 and res["audio"] > 100
                         and res["origen_ajeno"] == "rechazado" and res["reproductor"] == "ok"
                         and res["karaoke"].get("state") == "ready")
    res["retraso_peor_s"] = round(worst, 2)
    res["arranque_ia_s"] = round(ready - t0, 1) if ready else None
    with open(report, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    for p in CHILDREN:
        p.terminate()
    os._exit(0 if res["ok"] else 1)


INSTANCE = os.path.join(hardware.DATA, "instancia.json")


def first_instance():
    """True si somos la única copia; si no, deja constancia para la siguiente."""
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    h = k.CreateMutexW(None, False, "EspectroVisualizador")     # también lo mira el instalador
    if ctypes.get_last_error() != 183:                          # ERROR_ALREADY_EXISTS
        first_instance.handle = h
        return True
    k.CloseHandle(ctypes.c_void_p(h))
    return False


def announce():
    try:
        os.makedirs(hardware.DATA, exist_ok=True)
        with open(INSTANCE, "w", encoding="utf-8") as f:
            json.dump({**NET, "token": TOKEN, "pid": os.getpid()}, f)
    except OSError as e:
        log("instancia:", e)


def hand_over(paths):
    """Pasa los archivos a la copia que ya está abierta y la trae delante."""
    import ctypes
    import urllib.request
    try:
        with open(INSTANCE, encoding="utf-8") as f:
            o = json.load(f)
        ctypes.windll.user32.AllowSetForegroundWindow(int(o["pid"]))
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://127.0.0.1:{o['http']}/open", json.dumps(paths).encode(),
                                     {"X-Espectro": o["token"]})
        with op.open(req, timeout=5) as r:
            if not json.loads(r.read())["window"]:
                NET.update(http=o["http"], ws=o["ws"])
                open_browser_window()
        return True
    except Exception:  # noqa: BLE001
        return False


def show():
    """Ventana propia y, si WebView2 no está o falla, una de Edge/Chrome."""
    try:
        native_window()
        return True
    except Exception as e:  # noqa: BLE001
        log("sin ventana nativa:", e)
        WINDOW.clear()
        open_browser_window()
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("archivos", nargs="*")
    ap.add_argument("--file")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--selftest")
    ap.add_argument("--browser", action="store_true")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--no-stems", action="store_true")
    args = ap.parse_args()

    boost_process()

    paths = [os.path.abspath(p) for p in args.archivos]
    if not (args.selftest or args.headless):
        # ¿Ya está abierta (o abriéndose)? Le pasamos los archivos y listo.
        until = time.monotonic() + 30
        while not first_instance():
            if hand_over(paths):
                return
            if time.monotonic() > until:
                log("hay otra copia que no responde")
                return
            time.sleep(0.2)
    LIB.open(paths) if paths else None

    ready, stop = threading.Event(), threading.Event()
    t = threading.Thread(target=lambda: asyncio.run(engine(args, ready, stop)), daemon=True)
    t.start()
    if not ready.wait(30):
        log("el motor no arranca")
        shutdown()
    if not (args.selftest or args.headless):
        announce()

    if args.selftest:
        selftest(args.selftest)
    elif args.headless:
        t.join()
    elif args.browser:
        open_browser_window()
        t.join()
    else:
        if not show():           # bloquea hasta que cierras la ventana
            asyncio.run_coroutine_threadsafe(auto_exit(HUB[0]), HUB[0].loop)
            t.join()
        stop.set()
        shutdown()


if __name__ == "__main__":
    setup_log()
    mp.freeze_support()
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
