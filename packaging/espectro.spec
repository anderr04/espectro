# PyInstaller: carpeta con Espectro.exe (sin PyTorch). Se usa desde tools/build.ps1
import os
from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
datas = [(os.path.join(ROOT, "web"), "web"), (os.path.join(ROOT, "espectro.ico"), "."),
         (os.path.join(ROOT, "models"), "models"),
         (os.path.join(ROOT, "LICENSE"), "."), (os.path.join(ROOT, "THIRD_PARTY.md"), ".")]
binaries, hidden = [], ["websockets.asyncio.server", "websockets.sync.client", "demix", "stems", "hardware", "player", "karaoke", "lyrics", "tinytag"]
for pkg in ("onnxruntime", "openvino", "pyaudiowpatch", "webview"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += [x for x in h if ".tools" not in x and ".test" not in x and ".transformers" not in x
               and ".quantization" not in x and ".torch" not in x]

a = Analysis([os.path.join(ROOT, "app.py")], pathex=[ROOT], datas=datas, binaries=binaries,
             hiddenimports=hidden, noarchive=False,
             excludes=["torch", "tkinter", "matplotlib", "PIL", "scipy", "pandas", "IPython", "pytest",
                       "PyQt5", "PyQt6", "PySide2", "PySide6", "onnx", "sympy", "openvino.torch"])

# De OpenVINO solo hace falta la integrada de Intel y leer ONNX
DROP = ("openvino_intel_npu", "openvino_intel_cpu", "openvino_hetero", "openvino_auto", "openvino_tensorflow",
        "openvino_paddle", "openvino_pytorch", "openvino_jax", "openvino_c.", "openvino_ir_frontend_debug")


def keep(e):
    n = os.path.basename(e[0]).lower()
    p = e[0].replace("\\", "/").lower()
    return not (n.startswith(DROP) or "/include/" in p or n.endswith((".lib", ".pyi", ".h", ".hpp", ".cmake"))
                or "openvino/tools" in p or "onnxruntime/tools" in p or "onnxruntime/transformers" in p)


a.binaries = [e for e in a.binaries if keep(e)]
a.datas = [e for e in a.datas if keep(e)]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Espectro", console=False, upx=False,
          icon=os.path.join(ROOT, "espectro.ico"), version=os.path.join(SPECPATH, "version.txt"))
coll = COLLECT(exe, a.binaries, a.datas, name="Espectro", upx=False)
