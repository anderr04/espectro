"""Separación de stems (voz / batería / bajo / otros) en un proceso aparte.

Va en su propio proceso para que la IA nunca le quite tiempo (GIL) a la
captura de audio ni al envío a la ventana. El audio le llega por memoria
compartida y los resultados vuelven por una cola.

Al arrancar elige motor según el equipo: gráfica dedicada, integrada
(OpenVINO o DirectML) o procesador. Antes de fiarse de una gráfica compara su
resultado con el del procesador, porque hay drivers que devuelven basura.
"""

import os
import time

import numpy as np

import hardware

RING_FRAMES = 1 << 21          # ~43 s a 48 kHz, estéreo float32 (16 MiB)
COLS_PER_SEC = 200             # debe coincidir con viz.js
CTX = 0.12                     # s de contexto futuro
MIN_PERIOD = 0.10              # s entre pasadas, como poco
MODES = ("auto", "cpu", "off")
PROBE_VERSION = 1              # súbelo si cambia el modelo o la elección


class SharedRing:
    """Anillo de audio en memoria compartida.
    ctl[0] = muestras escritas (absoluto), ctl[1] = sample rate,
    ctl[2] = 1 si la ventana está minimizada, ctl[3] = modo (índice de MODES),
    ctl[4] = 1 si la ventana avisa de que no llega a los fps."""

    def __init__(self, name=None):
        from multiprocessing import shared_memory
        nbytes = RING_FRAMES * 2 * 4 + 64
        if name is None:
            self.shm = shared_memory.SharedMemory(create=True, size=nbytes)
        else:
            self.shm = shared_memory.SharedMemory(name=name)
        self.ctl = np.ndarray((8,), dtype=np.int64, buffer=self.shm.buf, offset=0)
        self.ring = np.ndarray((RING_FRAMES, 2), dtype=np.float32, buffer=self.shm.buf, offset=64)
        self.name = self.shm.name
        if name is None:
            self.ctl[:] = 0

    def write(self, frames):
        n, size = len(frames), RING_FRAMES
        c = int(self.ctl[0])
        i = c % size
        first = min(n, size - i)
        self.ring[i:i + first] = frames[:first]
        if first < n:
            self.ring[:n - first] = frames[first:]
        self.ctl[0] = c + n                      # publicar después de escribir

    def read(self, end, n):
        out = np.zeros((n, 2), dtype=np.float32)
        start = max(end - n, 0)
        k = end - start
        if k <= 0:
            return out
        i0 = start % RING_FRAMES
        first = min(k, RING_FRAMES - i0)
        out[n - k:n - k + first] = self.ring[i0:i0 + first]
        if first < k:
            out[n - k + first:] = self.ring[:k - first]
        return out

    def close(self, unlink=False):
        del self.ctl, self.ring
        self.shm.close()
        if unlink:
            self.shm.unlink()


class Resampler:
    """Sinc con ventana, de `rate` a 44,1 kHz, acabando en la última muestra."""

    def __init__(self, rate, sr, n, taps=16):
        t = (np.arange(n) - n + 1) * (rate / sr)           # 0 = última muestra
        base = np.floor(t).astype(np.int64)
        off = np.arange(taps) - taps // 2 + 1
        self.need = int(-base[0]) + taps
        d = (t - base)[:, None] - off
        fc = min(1.0, sr / rate)
        w = np.sinc(d * fc) * np.cos(np.pi * np.clip(d / (taps + 1), -0.5, 0.5)) ** 2
        self.w = (w / w.sum(1, keepdims=True)).astype(np.float32)
        self.idx = np.clip(base[:, None] + off + self.need - 1, 0, self.need - 1)

    def __call__(self, x):
        """x (need, 2) → (2, n)"""
        return np.stack([np.einsum("ij,ij->i", x[:, c][self.idx], self.w) for c in (0, 1)])


# ---------------------------------------------------------------- elección

def physical_cores():
    try:
        import psutil
        return psutil.cpu_count(logical=False) or 4
    except Exception:  # noqa: BLE001
        return max(2, (os.cpu_count() or 4) // 2)


def build(choice):
    from demix import Demixer
    return Demixer(hardware.resource("models"), choice["engine"], choice["window"],
                   threads=choice.get("threads", 4), device=choice.get("device", 0),
                   cache=os.path.join(hardware.DATA, "cache"))


def faithful(net, ref_net):
    """¿Da esta gráfica lo mismo que el procesador?"""
    x = np.random.default_rng(1).normal(0, 0.1, (2, net.n)).astype(np.float32)
    x += 0.2 * np.sin(np.arange(net.n) * 0.02, dtype=np.float32)
    a, b = net(x, 8192), ref_net(x, 8192)
    return bool(np.isfinite(a).all() and np.abs(a - b).max() < 0.05 * np.abs(b).max())


def choose(mode, status, avoid_igpu=False):
    """Prueba los motores posibles y devuelve (red, elección). La elección se
    guarda: los siguientes arranques van directos."""
    cards = hardware.gpus()
    key = "|".join([str(PROBE_VERSION), mode, "noigpu" if avoid_igpu else "",
                    os.environ.get("PROCESSOR_IDENTIFIER", "")] + [g["name"] for g in cards])
    cfg = hardware.load_config()
    bad = set(cfg.get("bad", []))
    # si el arranque anterior murió probando un motor, no se vuelve a probar
    if cfg.get("trying"):
        bad.add(cfg["trying"])
        cfg = hardware.save_config(bad=sorted(bad), trying=None, choices={})
    saved = cfg.get("choices", {}).get(key)

    def attempt(choice):
        tag = f"{choice['engine']}:{choice['name']}"
        if tag in bad:
            return None
        gpu = choice["engine"] != "cpu"
        if gpu:
            hardware.save_config(trying=tag)
        try:
            net = build(choice)
            choice["infer"] = net.bench()
            return net
        except Exception as e:  # noqa: BLE001
            print("motor descartado:", tag, e, flush=True)
            return None
        finally:
            if gpu:
                hardware.save_config(trying=None)

    if saved:
        net = attempt(dict(saved))
        if net:
            # se repite con la ventana ya cargada; lo guardado pone el techo
            now = net.bench(15 if saved["engine"] != "cpu" else 2)
            return net, {**saved, "infer": min(now, saved["infer"] * 1.15)}

    status(state="eligiendo el mejor motor (solo la primera vez)…")
    cores = physical_cores()
    best = None
    for th in sorted({min(4, cores), max(2, min(8, cores - 2))}):
        c = {"engine": "cpu", "name": "CPU", "window": "1.5", "threads": th}
        net = attempt(c)
        if net and (best is None or c["infer"] < best[1]["infer"]):
            best = (net, c)
    if best is None:
        raise RuntimeError("el modelo no arranca")
    cpu_net = best[0]

    if mode == "auto":
        for g in cards:
            if g["integrated"] and avoid_igpu:
                continue
            engines = ["dml"]
            if g["vendor"] == 0x8086:
                engines.insert(0, "ovgpu")
            found = None
            for e in engines:
                c = {"engine": e, "name": g["name"], "device": g["index"], "window": "1.5",
                     "integrated": g["integrated"]}
                net = attempt(c)
                if net and not faithful(net, cpu_net):
                    print("resultado incorrecto:", e, g["name"], flush=True)
                    net = None
                if net and (found is None or c["infer"] < found[1]["infer"]):
                    found = (net, c)
            # la integrada también dibuja la ventana: tiene que compensar
            if found and found[1]["infer"] < best[1]["infer"] * (0.7 if g["integrated"] else 0.9):
                best = found
                break
    net, c = best
    choices = {**hardware.load_config().get("choices", {}), key: c}
    hardware.save_config(choices=choices)
    return net, c


# ---------------------------------------------------------------- proceso

def worker(shm_name, out_q, stop_evt):
    """Bucle del proceso de stems."""
    import multiprocessing as mp
    parent = mp.parent_process()
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.SetErrorMode(0x8003)                         # sin diálogos si algo peta
        ctypes.windll.winmm.timeBeginPeriod(1)

        class Throttle(ctypes.Structure):              # que Windows no lo mande a "eficiencia"
            _fields_ = [("v", ctypes.c_ulong), ("mask", ctypes.c_ulong), ("state", ctypes.c_ulong)]
        t = Throttle(1, 1 | 4, 0)
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetProcessInformation(ctypes.c_void_p(k.GetCurrentProcess()), 4,
                                ctypes.byref(t), ctypes.sizeof(t))
    except Exception:  # noqa: BLE001
        pass

    ring = SharedRing(shm_name)

    def status(**kw):
        out_q.put({"type": "stemstate", **kw})

    def alive():
        return not stop_evt.is_set() and (parent is None or parent.is_alive())

    while alive():
        mode = MODES[int(ring.ctl[3])]
        if mode == "off":
            status(state="apagada", mode=mode)
            while alive() and int(ring.ctl[3]) == MODES.index("off"):
                time.sleep(0.1)
            continue
        status(state="cargando…", mode=mode)
        try:
            net, choice = choose(mode, lambda **kw: status(mode=mode, **kw),
                                 hardware.load_config().get("avoid_igpu", False))
        except Exception as e:  # noqa: BLE001
            status(state="no disponible", error=str(e), mode=mode)
            return
        run_engine(ring, net, choice, mode, out_q, status, alive)
        del net
    ring.close()


def run_engine(ring, net, choice, mode, out_q, status, alive):
    from demix import SR
    gpu, infer = choice["engine"] != "cpu", choice["infer"]
    try:                                               # en GPU casi no usa CPU: prioridad alta
        import psutil
        psutil.Process().nice(psutil.HIGH_PRIORITY_CLASS if gpu else psutil.NORMAL_PRIORITY_CLASS)
    except Exception:  # noqa: BLE001
        pass
    period = max(MIN_PERIOD, infer * (1.6 if choice.get("integrated") else 1.25))
    expected = CTX + period + infer * 1.4 + 0.05
    status(state="ready", mode=mode, engine=choice["engine"], device=hardware.short(choice["name"]),
           integrated=bool(choice.get("integrated")),
           period=round(period, 3), infer=round(infer, 3), expected=round(expected, 3))
    emitted, cur_rate, rs, fails = None, None, None, 0
    t_next = time.perf_counter()
    while alive() and MODES[int(ring.ctl[3])] == mode:
        if int(ring.ctl[4]) and choice.get("integrated"):
            hardware.save_config(avoid_igpu=True)      # la integrada no da para las dos cosas
            return
        end, rate = int(ring.ctl[0]), int(ring.ctl[1])
        if rate <= 0 or end <= 0 or ring.ctl[2]:
            time.sleep(0.05)
            continue
        if rate != cur_rate:
            cur_rate, emitted, rs = rate, None, Resampler(rate, SR, net.n)
        hop = round(rate / COLS_PER_SEC)
        k_end = (end - int(CTX * rate)) // hop
        if emitted is None or k_end - emitted > COLS_PER_SEC * (net.n / SR - CTX - 0.2):
            emitted = k_end - int(period * COLS_PER_SEC) - 1
        if k_end > emitted:
            x = rs(ring.read(end, rs.need))
            if float(x.std()) < 1e-5:                  # silencio: ni se molesta
                v = np.zeros((k_end - emitted, 4), dtype=np.float32)
            else:
                tail = min(net.n, int((end - emitted * hop) * SR / rate) + 2 * hop)
                try:
                    out = net(x, tail)                 # (4, 2, tail)
                    if not np.isfinite(out).all():
                        raise RuntimeError("resultado no válido")
                    fails = 0
                except Exception as e:  # noqa: BLE001
                    print("fallo de la IA:", e, flush=True)
                    fails += 1
                    if fails >= 3:                     # p. ej. driver reiniciado
                        if not gpu:
                            raise
                        bad = hardware.load_config().get("bad", [])
                        hardware.save_config(choices={}, bad=sorted(
                            {*bad, f"{choice['engine']}:{choice['name']}"}))
                        return
                    time.sleep(0.2)
                    continue
                cs = np.concatenate([np.zeros((4, 1)), np.cumsum((out ** 2).mean(1), 1, np.float64)], 1)
                ks = np.arange(emitted, k_end)
                ratio = SR / rate
                # columna k = muestras [k*hop, (k+1)*hop); ventana de 2 hops
                a = np.clip((((ks - 0.5) * hop - end) * ratio + tail).astype(np.int64), 0, tail - 1)
                b = np.clip((((ks + 1.5) * hop - end) * ratio + tail).astype(np.int64), 1, tail)
                b = np.maximum(b, a + 1)
                v = np.sqrt(np.maximum(cs[:, b] - cs[:, a], 0) / (b - a)).T
            out_q.put({"type": "stems", "k0": int(emitted),
                       "v": [round(float(f), 5) for f in v.reshape(-1)]})
            emitted = k_end
        # ritmo fijo (no acumulativo) para que el retraso sea estable
        t_next += period
        now = time.perf_counter()
        if t_next < now - period:
            t_next = now
        time.sleep(max(0.0, t_next - now))
