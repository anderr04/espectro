"""Karaoke: separa una canción entera y la guarda lista para mezclar.

Solo se usa al reproducir un archivo y no comparte nada con el modo en vivo
(stems.py): tiene su proceso, su ventana de la IA, su propia comprobación de
cada gráfica y sus propios ajustes.

La ventana descodifica la canción (sabe abrir todo lo que suena) y manda aquí
el resultado. Se separa por tramos solapados y se guarda un WAV de 4 canales:
base izquierda y derecha, voz izquierda y derecha. Al ser un único archivo, la
base y la voz no pueden desfasarse.
"""

import hashlib
import json
import multiprocessing as mp
import os
import threading
import time
import wave
from urllib.parse import parse_qs, urlsplit

import numpy as np

import hardware
import lyrics
import player

SR = 44100
WINDOW = "7.8"                 # la duración con la que se entrenó HTDemucs
OVERLAP = 0.25                 # parte de cada tramo que se funde con el siguiente
MAX_SECONDS = 15 * 60
VERSION = 1                    # súbelo si cambia el modelo o el formato: invalida lo guardado
LIMIT_MB = 2048                # límite de la caché si no se cambia
TRY_MAX = 90                   # s para probar una gráfica; si no, el procesador
GPU_REST = 0.3                 # descanso entre tramos, para que la gráfica atienda al dibujo
SETTLED = ("ready", "apagada", "apagado", "no disponible")   # la IA en vivo ya no está arrancando


# ---------------------------------------------------------------- separación

def separate(net, x, progress=None):
    """x (2, N) a 44,1 kHz → voz (2, N). Cada tramo se funde con el siguiente;
    los pesos suman siempre 1, así que no hay saltos de nivel en las uniones."""
    n, total = net.n, x.shape[1]
    hop = int(n * (1 - OVERLAP))
    edge = n - hop
    ramp = ((np.arange(edge) + 0.5) / edge).astype(np.float32)
    w = np.ones(n, np.float32)
    w[:edge], w[hop:] = ramp, ramp[::-1]
    out = np.zeros((2, total), np.float32)
    starts = range(-edge, total, hop)              # antes del principio, silencio
    for i, s in enumerate(starts):
        a, b = max(s, 0), min(s + n, total)
        seg = np.zeros((2, n), np.float32)
        seg[:, a - s:b - s] = x[:, a:b]
        if float(seg.std()) > 1e-5:                # silencio: ni se molesta
            out[:, a:b] += (net(seg, n)[0] * w)[:, a - s:b - s]
        if progress:
            progress(i + 1, len(starts))
    return out


def save(path, mix, voice):
    """Escribe base y voz con una ganancia común a los cuatro canales: la base
    (mezcla − voz) puede pasar de ±1 aunque la mezcla no lo haga. La base se
    calcula ya en enteros, así que base + voz da la mezcla exacta.
    Devuelve lo que la ventana necesita para deshacer la ganancia."""
    peak_mix = peak_base = peak_voice = 0.0
    n, step = mix.shape[1], SR * 10
    for a in range(0, n, step):
        m, v = mix[:, a:a + step], voice[:, a:a + step]
        peak_mix = max(peak_mix, float(np.abs(m).max()))
        peak_voice = max(peak_voice, float(np.abs(v).max()))
        peak_base = max(peak_base, float(np.abs(m - v).max()))
    # un escalón de margen: es lo más que añade el redondeo
    gain = min(1.0, 32766 / 32767 / max(peak_mix, peak_base, peak_voice, 1e-9))
    with wave.open(path, "wb") as f:
        f.setparams((4, 2, SR, 0, "NONE", ""))
        for a in range(0, n, step):
            m = np.rint(mix[:, a:a + step] * (gain * 32767)).astype(np.int32)
            v = np.rint(voice[:, a:a + step] * (gain * 32767)).astype(np.int32)
            f.writeframes(np.concatenate([m - v, v]).T.astype("<i2").tobytes())
    return {"gain": gain, "peak_mix": peak_mix, "peak_base": peak_base, "frames": n}


# ---------------------------------------------------------------- motor

def candidates(cards, bad):
    """Motores de gráfica por probar, de mejor a peor: [(marca, elección)]."""
    out = []
    for g in cards:
        for e in (["ovgpu"] if g["vendor"] == 0x8086 else []) + ["dml"]:
            tag = f"{VERSION}:{e}:{g['name']}"
            if tag not in bad:
                out.append((tag, {"engine": e, "name": g["name"], "device": g["index"],
                                  "integrated": g["integrated"]}))
    return out


def same(a, b):
    """¿Da la gráfica (a) lo mismo que el procesador (b)? Todo el tramo y las
    cuatro pistas; el error admitido queda 40 dB por debajo de la música."""
    if a.shape != b.shape or not np.isfinite(a).all():
        return False
    err, ref = a - b, max(float(np.sqrt((b.sum(0) ** 2).mean())), 1e-6)
    return bool(np.sqrt((err ** 2).mean((1, 2))).max() < 0.01 * ref
                and np.abs(err).max() < 0.05 * max(float(np.abs(b).max()), 1e-6))


def reason(e):
    s = str(e).lower()
    if isinstance(e, MemoryError) or any(k in s for k in ("8007000e", "memory", "alloc", "887a0005", "887a0006")):
        return "no cabe en la memoria de la gráfica"
    return "la gráfica ha fallado"


class Engine:
    """Elige motor para la ventana larga y, si la gráfica falla a mitad, sigue
    con el procesador. `say` cuenta al proceso principal lo que va pasando."""

    def __init__(self, build, cards, cfg, sample, say, force=None):
        self.build, self.say, self.cpu_time = build, say, None
        self.net = self.choice = None
        ref = None
        for tag, c in [] if force == "cpu" else candidates(cards, cfg.get("bad", {})):
            say("trying", tag=tag)
            known = cfg.get("ok", {}).get(tag)
            try:
                net = build(c)
                net(sample, net.n)                 # la primera pasada reserva memoria: no cuenta
                got, t = self.timed(net, sample)
            except Exception as e:  # noqa: BLE001
                print("karaoke, motor descartado:", tag, e, flush=True)
                say("warn", text=f"{hardware.short(c['name'])}: {reason(e)} con la ventana larga")
                if c["integrated"]:                # en una dedicada puede ser pasajero (un juego abierto)
                    say("bad", tag=tag, why=reason(e))
                continue
            if known is None:
                if ref is None:
                    cpu = build({"engine": "cpu", "name": "CPU"})
                    ref, self.cpu_time = self.timed(cpu, sample)
                    del cpu
                if not same(got, ref):
                    say("bad", tag=tag, why="resultado incorrecto")
                    say("warn", text=f"{hardware.short(c['name'])}: resultado incorrecto con la ventana larga")
                    continue
                known = {"cpu": self.cpu_time}
                say("ok", tag=tag, info=known)
            self.cpu_time = known["cpu"]
            if t > self.cpu_time * (0.7 if c["integrated"] else 0.9):
                say("warn", text=f"{hardware.short(c['name'])}: más lenta que el procesador con la ventana larga")
                if c["integrated"]:
                    say("bad", tag=tag, why="más lenta que el procesador")
                continue
            self.net, self.choice = net, c
            break
        if self.net is None:
            self.to_cpu()
        self.n = self.net.n
        self.report()

    @staticmethod
    def timed(net, seg):
        t = time.perf_counter()
        out = net(seg, net.n)
        return out, time.perf_counter() - t

    def to_cpu(self):
        self.net = None                            # suelta la gráfica antes de cargar otra vez
        self.choice = {"engine": "cpu", "name": "CPU", "integrated": False}
        self.net = self.build(self.choice)

    def report(self):
        self.say("engine", engine=self.choice["engine"], name=hardware.short(self.choice["name"]),
                 dedicated=self.choice["engine"] != "cpu" and not self.choice["integrated"])

    def __call__(self, seg, tail):
        if self.choice["engine"] != "cpu":
            try:
                out, t = self.timed(self.net, seg)
                if not np.isfinite(out).all() or out[0].std() > 4 * seg.std():
                    raise RuntimeError("resultado no válido")
                # sin memoria propia Windows tira de la del sistema: no falla, se arrastra
                self.slow = getattr(self, "slow", 0) + 1 if t > self.cpu_time else 0
                if self.slow < 3:
                    time.sleep(t * GPU_REST)
                    return out
                why = "va más lenta que el procesador"
            except Exception as e:  # noqa: BLE001
                print("karaoke, fallo de la gráfica:", e, flush=True)
                why = reason(e)
            self.say("warn", text=f"{hardware.short(self.choice['name'])}: {why}. Sigo con el procesador")
            self.say("gpufail")
            self.to_cpu()
            self.report()
        return self.net(seg, tail)


def loudest(x, n):
    """El tramo con más energía: el mejor para comparar motores."""
    if x.shape[1] <= n:
        return np.pad(x, ((0, 0), (0, n - x.shape[1]))).astype(np.float32)
    e = [float((x[:, a:a + n] ** 2).sum()) for a in range(0, x.shape[1] - n + 1, n)]
    a = int(np.argmax(e)) * n
    return np.array(x[:, a:a + n], np.float32)


def worker(conn, pcm, frames, out, cfg, force):
    """Proceso de una sola canción: al acabar (o al cancelar) devuelve toda la memoria."""
    parent = mp.parent_process()
    try:
        import psutil
        me = psutil.Process()
        me.nice(getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 10))
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x8003)            # sin diálogos si algo peta
    except Exception:  # noqa: BLE001
        pass

    def say(kind, **kw):
        conn.send({"k": kind, **kw})

    def progress(i, n):
        if parent is not None and not parent.is_alive():
            os._exit(1)
        say("progress", value=i / n)

    try:
        from demix import FRAMES, HOP, Demixer
        from stems import physical_cores
        threads = max(1, physical_cores() - 1)

        def build(c):
            return Demixer(hardware.resource("models"), c["engine"], WINDOW, threads=threads,
                           device=c.get("device", 0), cache=os.path.join(hardware.DATA, "cache"), lean=True)
        x = np.memmap(pcm, np.float32, "r", shape=(2, frames))
        t0 = time.perf_counter()
        net = Engine(build, hardware.gpus(), cfg, loudest(x, FRAMES[WINDOW] * HOP), say, force)
        t1 = time.perf_counter()
        voice = separate(net, x, progress)
        t2 = time.perf_counter()
        meta = save(out, x, voice)
        say("done", meta={**meta, "engine": net.choice["engine"], "device": hardware.short(net.choice["name"]),
                          "load_s": round(t1 - t0, 2), "separate_s": round(t2 - t1, 2),
                          "save_s": round(time.perf_counter() - t2, 2)})
    except Exception as e:  # noqa: BLE001
        print("karaoke:", e, flush=True)
        full = isinstance(e, MemoryError) or "alloc" in str(e).lower()
        say("error", text="no hay memoria suficiente" if full else str(e)[:200])
    conn.close()


# ---------------------------------------------------------------- caché

class Cache:
    """Canciones ya separadas: <huella>.wav + <huella>.json (que se escribe el
    último y da la canción por buena). Al pasar del límite caen las que llevan
    más tiempo sin sonar."""

    def __init__(self, folder):
        self.folder, self.lock, self.hashes = folder, threading.RLock(), {}

    def settings(self, **kw):
        """Ajustes del karaoke, aparte de config.json para no pisarse con el modo en vivo."""
        path = os.path.join(self.folder, "ajustes.json")
        with self.lock:
            try:
                with open(path, encoding="utf-8") as f:
                    cfg = json.load(f)
            except (OSError, ValueError):
                cfg = {}
            if kw:
                cfg.update(kw)
                self.write(path, cfg)
            return cfg

    def write(self, path, obj):
        os.makedirs(self.folder, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)

    @property
    def limit(self):
        return int(self.settings().get("limit_mb", LIMIT_MB)) << 20

    def key(self, song):
        """Huella del contenido: da igual que el archivo se mueva o cambie de nombre."""
        st = os.stat(song)
        k = (song, st.st_size, st.st_mtime_ns)
        if k not in self.hashes:
            with open(song, "rb") as f:
                self.hashes[k] = hashlib.file_digest(f, "sha256").hexdigest()[:32] + f"-{VERSION}"
        return self.hashes[k]

    def file(self, key, ext=".wav"):
        return os.path.join(self.folder, key + ext)

    def get(self, key):
        """Datos de una canción guardada, o None. La marca como recién usada."""
        try:
            with open(self.file(key, ".json"), encoding="utf-8") as f:
                meta = json.load(f)
            if os.path.getsize(self.file(key)) < meta["frames"] * 8:
                return None
            os.utime(self.file(key, ".json"))
            return meta
        except (OSError, ValueError, KeyError):
            return None

    def put(self, key, tmp, meta):
        os.replace(tmp, self.file(key))
        self.write(self.file(key, ".json"), meta)
        self.trim(key)

    def songs(self):
        """[(último uso, bytes, huella)], la más antigua primero."""
        out = []
        try:
            with os.scandir(self.folder) as it:
                for e in it:
                    if e.name.endswith(".wav"):
                        key = e.name[:-4]
                        try:
                            used = os.path.getmtime(self.file(key, ".json"))
                        except OSError:
                            used = 0.0             # sin .json: resto de algo a medias
                        out.append((used, e.stat().st_size, key))
        except OSError:
            pass
        return sorted(out)

    def drop(self, key):
        for ext in (".wav", ".json"):              # si está sonando, Windows no deja: se queda entera
            try:
                os.remove(self.file(key, ext))
            except FileNotFoundError:
                pass
            except OSError:
                return False
        return True

    def trim(self, keep=None, limit=None):
        """Borra lo más antiguo hasta caber. Nunca la canción en uso."""
        with self.lock:
            songs, limit = self.songs(), self.limit if limit is None else limit
            total = sum(s for _, s, _ in songs)
            for _, size, key in songs:
                if total <= limit:
                    break
                if key != keep and self.drop(key):
                    total -= size
            return total

    def sweep(self):
        """Quita los temporales de un cierre a medias."""
        try:
            for n in os.listdir(self.folder):
                if n.endswith((".pcm", ".part")):
                    os.remove(os.path.join(self.folder, n))
        except OSError:
            pass


# ---------------------------------------------------------------- trabajos

class Job:
    def __init__(self, song, key, pcm, frames):
        self.song, self.key, self.pcm, self.frames = song, key, pcm, frames
        self.state, self.progress, self.warns = "preparando", 0.0, []
        self.engine, self.dedicated, self.error, self.meta = "", False, "", None
        self.proc, self.cancelled = None, False
        self.trying = ""                           # gráfica que se está probando por primera vez
        self.gpufail = False                       # la gráfica ha fallado por el camino
        self.shared = False                        # ha trabajado a la vez que la IA en vivo


class Karaoke:
    """Un trabajo como mucho. `live` dice cómo está la IA en vivo y `rest` la
    pone a descansar mientras compiten por el mismo procesador o gráfica. Al
    acabar, `after` vuelve a medir su retraso y `relaunch` la arranca de nuevo si
    la gráfica se cayó por culpa del karaoke."""

    def __init__(self, library, folder=None, live=lambda: {}, rest=lambda on: None, after=lambda: None,
                 relaunch=lambda: None, target=worker):
        self.lib, self.live, self.rest, self.target = library, live, rest, target
        self.after, self.relaunch = after, relaunch
        self.cache = Cache(folder or os.path.join(hardware.DATA, "karaoke"))
        self.lyrics = lyrics.Lyrics(self.cache)
        self.lock = threading.RLock()
        self.job, self.thread, self.epoch, self.resting, self.swept = None, None, 0, False, False
        self.playing = None                        # huella de la canción que se está mezclando
        self.force = None                          # "cpu" para no usar la gráfica (pruebas)

    # --- estado para la ventana

    def state(self, song):
        path = self.lib.path(song)
        if path is None:
            return {"state": "none"}
        j = self.job if self.job and self.job.song == song else None
        warn = " · ".join(j.warns) if j else ""
        if j and j.state != "ready":
            return {"state": j.state, "progress": round(j.progress, 3), "engine": j.engine,
                    "trying": j.trying, "warn": warn, "error": j.error, "resting": self.resting}
        try:
            key = self.cache.key(path)
        except OSError:                            # el archivo ya no está
            return {"state": "none"}
        meta = self.cache.get(key)
        if meta is None:
            return {"state": "none"}
        self.playing = key
        return {"state": "ready", "progress": 1, "meta": meta, "warn": warn}

    # --- trabajo

    def start(self, song, pcm, frames, epoch):
        """Empieza a separar. False si mientras llegaba el audio se canceló."""
        with self.lock:
            if epoch != self.epoch:
                return False
            self.stop()
            job = self.job = Job(song, self.cache.key(self.lib.path(song)), pcm, frames)
            self.thread = threading.Thread(target=self.run, args=(job,), daemon=True)
            self.thread.start()
        return True

    def stop(self):
        """Cancela lo que haya y devuelve la IA en vivo a su sitio."""
        with self.lock:
            self.epoch += 1
            job, self.job = self.job, None
            if job:
                job.cancelled = True
                if job.proc:
                    job.proc.kill()
            self.yield_live(False)

    def close(self):
        """Al salir de la aplicación: mata el proceso y no deja temporales."""
        self.stop()
        if self.thread:
            self.thread.join(3)

    @property
    def busy(self):
        return bool(self.job and self.job.state in ("preparando", "separando"))

    def yield_live(self, on):
        if on != self.resting:
            self.resting = on
            self.rest(on)

    def balance(self, job):
        """¿Tiene que descansar la IA en vivo? Sí mientras se prueba el motor (que
        no le falte memoria) y mientras las dos usen procesador o integrada."""
        with self.lock:
            if job.cancelled:
                return
            live = self.live() or {}
            alone = live.get("engine", "cpu") != "cpu" and not live.get("integrated")
            self.yield_live(not job.engine or not (alone or job.dedicated))
            job.shared |= not self.resting

    def run(self, job):
        part = self.cache.file(job.key, ".part")
        cfg = hardware.load_config()
        before = {"bad": cfg.get("bad", []), "choices": cfg.get("choices", {})}
        try:
            # recién abierta, la IA en vivo está midiendo motores: no estorbar
            until = time.monotonic() + 60
            while (not job.cancelled and time.monotonic() < until
                   and (self.live() or {}).get("state", "ready") not in SETTLED):
                time.sleep(0.2)
            for force in (self.force, "cpu"):
                failed = self.attempt(job, part, force)
                if not failed or job.cancelled:
                    break
                tag, slow = failed                 # ese motor no se repite
                job.gpufail |= not slow
                self.mark("bad", tag, "tarda demasiado" if slow else "se cerró de golpe")
                job.warns.append(f"La gráfica {'tarda demasiado' if slow else 'ha fallado'}: sigo con el procesador")
        except Exception as e:  # noqa: BLE001
            print("karaoke:", e, flush=True)
            job.state, job.error = "error", str(e)[:200]
        finally:
            for f in (job.pcm, part):
                try:
                    os.remove(f)
                except OSError:
                    pass
            with self.lock:
                if not job.cancelled:
                    self.yield_live(False)
            if job.gpufail:
                self.protect_live(before)
            elif job.shared:
                self.after()

    def attempt(self, job, part, force):
        """Una pasada en su proceso. Si el motor se cae o no acaba de arrancar,
        devuelve (su marca, si fue por lento)."""
        ctx = mp.get_context("spawn")
        rx, tx = ctx.Pipe(False)
        with self.lock:
            if job.cancelled:
                return None
            job.engine, job.state = "", "preparando"
            job.proc = ctx.Process(target=self.target, daemon=True,
                                   args=(tx, job.pcm, job.frames, part, self.cache.settings(), force))
            job.proc.start()
        tx.close()
        tag, over, since = None, False, 0.0
        self.balance(job)
        while not over:
            try:
                if not rx.poll(0.5):
                    self.balance(job)              # la IA en vivo ha podido cambiar de motor
                    if tag and not job.engine and time.monotonic() - since > TRY_MAX:
                        job.proc.kill()
                        job.proc.join(5)
                        rx.close()
                        return tag, True
                    continue
                m = rx.recv()
            except (EOFError, OSError):
                break
            k = m["k"]
            if k == "trying":
                tag, since = m["tag"], time.monotonic()
                known = self.cache.settings().get("ok", {})
                job.trying = "" if tag in known else hardware.short(tag.split(":", 2)[2])
            elif k in ("ok", "bad"):
                self.mark(k, m["tag"], m.get("info") or m.get("why"))
            elif k == "warn":
                job.warns.append(m["text"])
            elif k == "gpufail":
                job.gpufail = True
            elif k == "engine":
                job.engine, job.dedicated, job.state = m["name"], m["dedicated"], "separando"
                if m["engine"] == "cpu":
                    tag = None
            elif k == "progress":
                job.progress = m["value"]
            elif k == "error":
                job.state, job.error, over = "error", m["text"], True
            elif k == "done":
                over = True
                with self.lock:
                    if not job.cancelled:
                        self.playing = job.key
                        self.cache.put(job.key, part, m["meta"])
                        job.meta, job.state = m["meta"], "ready"
            self.balance(job)
        job.proc.join(5)
        rx.close()
        if over or job.cancelled:
            return None
        if tag is None:
            job.state, job.error = "error", "el proceso se ha cerrado"
            return None
        return tag, False

    def mark(self, kind, tag, value):
        cur = self.cache.settings().get(kind, {})
        self.cache.settings(**{kind: {**cur, tag: value}})

    def protect_live(self, before):
        """Si la gráfica se ha caído por culpa del karaoke, que el modo en vivo no
        dé por malo su motor, que sí funciona con su ventana."""
        time.sleep(3)
        if hardware.load_config().get("bad", []) != before["bad"]:
            self.relaunch()
            hardware.save_config(trying=None, **before)

    # --- HTTP (/karaoke/…), llamado desde app.py

    def http(self, h, origin):
        u = urlsplit(h.path)
        what, _, song = u.path.removeprefix("/karaoke/").partition("/")
        if not h.local():
            return h.send_error(403)
        try:
            return self.route(h, origin, what, song, parse_qs(u.query))
        except (ValueError, KeyError, TypeError):
            return h.send_error(400)

    def route(self, h, origin, what, song, query):
        if h.command == "GET":
            if what == "state":
                return h.reply(json.dumps(self.state(song)).encode())
            if what == "settings":
                songs = self.cache.songs()
                return h.reply(json.dumps({"limit_mb": self.cache.limit >> 20, "songs": len(songs),
                                           "used_mb": round(sum(s for _, s, _ in songs) / 2**20)}).encode())
            path = self.lib.path(song) if what in ("audio", "lyrics") else None
            if path is None or not os.path.isfile(path):
                return h.send_error(404)
            if what == "lyrics":
                return h.reply(json.dumps(self.lyrics.load(path)).encode())
            return player.send_file(h, self.cache.file(self.cache.key(path)))
        # las órdenes, solo desde nuestra propia ventana
        if h.headers.get("Origin") != origin:
            return h.send_error(403)
        n = int(h.headers.get("Content-Length") or 0)
        if what == "start":
            return self.receive(h, song, int(query["frames"][0]), n)
        body = h.rfile.read(n) if 0 < n < 4096 else b""
        if what == "cancel":
            self.stop()
            self.playing = None
        elif what == "settings":
            mb = int(json.loads(body)["limit_mb"])
            self.cache.settings(limit_mb=min(1 << 20, max(100, mb)))
            self.cache.trim(self.playing)
        elif what == "clear":
            self.cache.trim(self.playing, 0)
            self.lyrics.clear(self.playing)
        elif what == "lyrics" and self.lib.path(song):
            return h.reply(json.dumps(self.lyrics.order(self.lib.path(song), json.loads(body))).encode())
        else:
            return h.send_error(404)
        return h.reply(b"{}")

    def receive(self, h, song, frames, n):
        """Canción descodificada: canal izquierdo entero y luego el derecho, en float32."""
        if self.lib.path(song) is None or not 0 < frames <= MAX_SECONDS * SR or n != frames * 8:
            return h.send_error(400)
        with self.lock:
            epoch = self.epoch
            if not self.swept and self.job is None:
                self.swept = True
                self.cache.sweep()
        os.makedirs(self.cache.folder, exist_ok=True)
        pcm = self.cache.file(f"{self.cache.key(self.lib.path(song))}-{time.monotonic_ns()}", ".pcm")
        left = n
        try:
            with open(pcm, "wb") as f:
                while left > 0:
                    part = h.rfile.read(min(left, 1 << 20))
                    if not part:
                        break
                    f.write(part)
                    left -= len(part)
        except OSError as e:                       # disco lleno o la ventana ha cortado
            print("karaoke:", e, flush=True)
        if left or not self.start(song, pcm, frames, epoch):
            try:
                os.remove(pcm)
            except OSError:
                pass
            return h.send_error(409)
        return h.reply(b"{}")


def check(x):
    """Autocomprobación: separa x (2, N) de verdad, en su proceso y sin tocar la caché."""
    import tempfile
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        song, pcm = os.path.join(d, "cancion"), os.path.join(d, "x.pcm")
        for f in (song, pcm):
            np.ascontiguousarray(x, np.float32).tofile(f)
        k = Karaoke(SimpleNamespace(path=lambda _: song), d)
        t = time.monotonic()
        k.start("x", pcm, x.shape[1], k.epoch)
        while (s := k.state("x"))["state"] in ("preparando", "separando") and time.monotonic() - t < 180:
            time.sleep(0.1)
        k.close()
        return {**s, "s": round(time.monotonic() - t, 1)}
