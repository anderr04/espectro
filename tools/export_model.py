"""Convierte HTDemucs (PyTorch) a ONNX, sin la STFT (se calcula fuera, en numpy).

Solo hace falta para regenerar models/. Necesita: torch, demucs, onnx.
Saca un grafo por cada duración de ventana; todos comparten htdemucs.bin. La
primera ventana (la del modo en vivo) decide ese archivo; lo que solo usa otra
va dentro de su .onnx, así que añadir ventanas no cambia nada de lo anterior.

    python tools/export_model.py models
"""
import hashlib
import os
import sys
import tempfile

import numpy as np
import onnx
import torch
from demucs.pretrained import get_model
from onnx import TensorProto, external_data_helper as ext, numpy_helper

HOP = 1024
FRAMES = {"1.5": 65, "7.8": 336}     # segundos aprox. -> tramas de 1024 muestras (vivo, karaoke)
ORDER = ("vocals", "drums", "bass", "other")


class Core(torch.nn.Module):
    """mezcla + espectro → (espectro por stem, onda por stem)."""

    def __init__(self, m):
        super().__init__()
        self.m = m
        self.idx = [m.sources.index(s) for s in ORDER]

    def forward(self, mix, spec):
        m, got = self.m, {}
        m._spec = lambda x: None
        m._magnitude = lambda z: spec

        def mask(z, x):
            got["x"] = x
            return None
        m._mask = mask
        m._ispec = lambda z, length=None, scale=0: 0.0
        # Las entradas llegan ya normalizadas (lo hace demix.py).
        mean, std = torch.Tensor.mean, torch.Tensor.std
        torch.Tensor.mean = lambda x, **k: torch.zeros([x.shape[0]] + [1] * (x.ndim - 1), dtype=x.dtype)
        torch.Tensor.std = lambda x, **k: torch.ones([x.shape[0]] + [1] * (x.ndim - 1), dtype=x.dtype)
        try:
            xt = m(mix)
        finally:
            torch.Tensor.mean, torch.Tensor.std = mean, std
        return got["x"][0, self.idx], xt[0, self.idx]


def main(out):
    os.makedirs(out, exist_ok=True)
    model = get_model("htdemucs").models[0].cpu().eval()
    model.use_train_segment = False
    for p in model.parameters():
        p.requires_grad_(False)
    torch.backends.mha.set_fastpath_enabled(False)     # la atención "rápida" no se exporta
    core = Core(model).eval()
    blob, seen = bytearray(), {}
    for name, frames in FRAMES.items():
        n = frames * HOP
        mix, spec = torch.randn(1, 2, n) * 0.1, torch.randn(1, 4, 2048, frames)
        with tempfile.TemporaryDirectory() as tmp:
            f = os.path.join(tmp, "m.onnx")
            with torch.no_grad():
                torch.onnx.export(core, (mix, spec), f, dynamo=False, opset_version=17,
                                  input_names=["mix", "spec"], output_names=["fspec", "wave"],
                                  do_constant_folding=True)
            g = onnx.load(f)
        for t in g.graph.initializer:
            a = numpy_helper.to_array(t)
            if a.nbytes < 4096:
                continue
            raw = np.ascontiguousarray(a).tobytes()
            h = hashlib.sha256(raw).hexdigest()
            if h not in seen:
                if name != next(iter(FRAMES)):
                    continue
                blob.extend(bytes(-len(blob) % 4096))
                seen[h] = len(blob)
                blob.extend(raw)
            t.ClearField("raw_data")
            t.ClearField("float_data")
            t.raw_data = b""
            ext.set_external_data(t, "htdemucs.bin", seen[h], len(raw))
            t.ClearField("raw_data")
            t.data_location = TensorProto.EXTERNAL
        # con otros pesos daría basura sin avisar: se apunta cuáles son los suyos
        weights = hashlib.sha256(blob).hexdigest()
        if name != next(iter(FRAMES)):
            onnx.helper.set_model_props(g, {"pesos": weights})
        path = os.path.join(out, f"htdemucs_{name}.onnx")
        with open(path, "wb") as fh:
            fh.write(g.SerializeToString())
        print(path, os.path.getsize(path) // 1024, "KB")
    with open(os.path.join(out, "htdemucs.bin"), "wb") as fh:
        fh.write(blob)
    print("pesos:", len(blob) // 2**20, "MB", weights)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "models")
