"""HTDemucs sin PyTorch: ONNX en cualquier GPU (DirectML), OpenVINO o CPU.

La red va en ONNX; la STFT y su inversa se hacen aquí con numpy porque los
conversores no las soportan. Solo se reconstruye el final de la ventana, que
es lo único que se dibuja.
"""

import os
import time

import numpy as np

SR = 44100
HOP, NFFT = 1024, 4096
FRAMES = {"1.5": 65, "7.8": 336}     # segundos aprox. -> tramas de 1024 muestras (vivo, karaoke)
WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(NFFT) / NFFT)).astype(np.float32)
NORM = np.float32(np.sqrt(NFFT))


def stft(x):
    """x (2, L), L múltiplo de HOP → (1, 4, 2048, L/HOP), igual que demucs._spec."""
    T = x.shape[1] // HOP
    p = HOP // 2 * 3
    x = np.pad(x, ((0, 0), (p, p)), mode="reflect")
    # tramas 2..T+2 de una STFT centrada: la i empieza en i*HOP de `x` ya relleno
    f = np.lib.stride_tricks.sliding_window_view(x, NFFT, axis=1)[:, ::HOP][:, :T]
    z = np.fft.rfft(f * WINDOW, axis=2)[..., :2048].astype(np.complex64) / NORM   # (2, T, F)
    out = np.empty((1, 4, 2048, T), np.float32)
    for c in range(2):
        out[0, 2 * c] = z[c].real.T
        out[0, 2 * c + 1] = z[c].imag.T
    return out


def istft_tail(spec, tail):
    """Últimas `tail` muestras de la inversa. spec: (4, 4, 2048, T) → (4, 2, tail)."""
    T = spec.shape[3]
    k = min(T, tail // HOP + 6)                   # tramas que tocan la cola
    s = spec[..., T - k:]
    z = np.zeros((4, 2, k, NFFT // 2 + 1), np.complex64)
    for c in range(2):
        z[:, c, :, :2048] = (s[:, 2 * c] + 1j * s[:, 2 * c + 1]).transpose(0, 2, 1)
    f = np.fft.irfft(z, n=NFFT, axis=3).astype(np.float32) * (WINDOW * NORM)
    # la trama i cubre [i*HOP - p, i*HOP - p + NFFT) de la señal
    n = (k - 1) * HOP + NFFT
    y, w = np.zeros((4, 2, n), np.float32), np.zeros(n, np.float32)
    w2 = WINDOW ** 2
    for i in range(k + 2):                        # demucs añade 2 tramas vacías al final
        if i < k:
            y[:, :, i * HOP:i * HOP + NFFT] += f[:, :, i]
        w[i * HOP:i * HOP + NFFT] += w2[:n - i * HOP]
    end = k * HOP + HOP // 2 * 3                  # final de la señal dentro de y
    return y[:, :, end - tail:end] / np.maximum(w[end - tail:end], 1e-3)


# ---------------------------------------------------------------- motores

class OrtEngine:
    def __init__(self, path, kind, threads, device, lean=False):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.log_severity_level = 3
        if kind == "dml":
            so.enable_mem_pattern = False
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            # con la fusión de grafos DirectML devuelve basura con este modelo
            so.add_session_config_entry("ep.dml.disable_graph_fusion", "1")
            prov = [("DmlExecutionProvider", {"device_id": str(device)})]
        else:
            so.intra_op_num_threads = threads
            so.add_session_config_entry("session.intra_op.allow_spinning", "0")
            if lean:                           # la mitad de memoria con la ventana larga, igual de rápido
                so.enable_cpu_mem_arena = so.enable_mem_pattern = False
            prov = ["CPUExecutionProvider"]
        self.s = ort.InferenceSession(path, so, providers=prov)
        if kind == "dml" and "DmlExecutionProvider" not in self.s.get_providers():
            raise RuntimeError("DirectML no disponible")

    def __call__(self, mix, spec):
        return self.s.run(None, {"mix": mix, "spec": spec})


class OvEngine:
    def __init__(self, path, device, cache):
        import openvino as ov
        core = ov.Core()
        if not any(d.split(".")[0] == device for d in core.available_devices):
            raise RuntimeError("OpenVINO sin " + device)
        os.makedirs(cache, exist_ok=True)
        self.m = core.compile_model(path, device, {"PERFORMANCE_HINT": "LATENCY", "CACHE_DIR": cache})
        self.r = self.m.create_infer_request()

    def __call__(self, mix, spec):
        r = self.r.infer({"mix": mix, "spec": spec}, share_inputs=True)
        return [r[0], r[1]]


class Demixer:
    def __init__(self, models, engine, window, threads=4, device=0, cache=None, lean=False):
        self.T = FRAMES[window]
        self.n = self.T * HOP
        path = os.path.join(models, f"htdemucs_{window}.onnx")
        if engine in ("dml", "cpu"):
            self.net = OrtEngine(path, engine, threads, device, lean)
        else:
            self.net = OvEngine(path, "GPU", cache)
        self.engine, self.window = engine, window

    def __call__(self, x, tail):
        """x (2, n) a 44,1 kHz → (voz, batería, bajo, otros) (4, 2, tail)."""
        m = x.mean()
        s = x.mean(0).std() + 1e-8
        x = ((x - m) / s).astype(np.float32)
        z = stft(x)
        # normalización interna de HTDemucs, sacada de la red
        mz, sz, mx, sx = z.mean(), z.std() + 1e-5, x.mean(), x.std() + 1e-5
        spec, wave = self.net(((x - mx) / sx)[None], (z - mz) / sz)
        k = min(self.T, tail // HOP + 6)
        y = istft_tail(np.asarray(spec)[..., -k:] * sz + mz, tail)
        return (y + np.asarray(wave)[:, :, -tail:] * sx + mx) * s

    def bench(self, n=3):
        x = np.random.default_rng(0).normal(0, 0.1, (2, self.n)).astype(np.float32)
        t = []
        for _ in range(n + 1):
            a = time.perf_counter()
            self(x, SR // 2)
            t.append(time.perf_counter() - a)
        # algo por debajo de la mediana: al arrancar, la ventana también carga
        return sorted(t[1:])[n // 3]
