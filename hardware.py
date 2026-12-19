"""Qué gráficas hay, dónde se guardan los ajustes y qué motor de IA conviene."""

import ctypes
import json
import os
import sys
from ctypes import wintypes

APP = "Espectro"
DATA = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)


def resource(*parts):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def load_config():
    try:
        with open(os.path.join(DATA, "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(**kw):
    cfg = {**load_config(), **kw}
    try:
        os.makedirs(DATA, exist_ok=True)
        tmp = os.path.join(DATA, f"config.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(DATA, "config.json"))
    except OSError:
        pass
    return cfg


class _Desc(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", wintypes.UINT),
                ("DeviceId", wintypes.UINT), ("SubSysId", wintypes.UINT),
                ("Revision", wintypes.UINT), ("VideoMem", ctypes.c_size_t),
                ("SystemMem", ctypes.c_size_t), ("SharedMem", ctypes.c_size_t),
                ("Luid", ctypes.c_int64), ("Flags", wintypes.UINT)]


def gpus():
    """Gráficas reales según DXGI, en el orden que usa DirectML.
    [{index, name, vendor, mem, integrated}], la más potente primero."""
    out = []
    try:
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(
            bytes.fromhex("78ae0a776ff2ba4da829253c83d1b387"))     # IDXGIFactory1
        fac = ctypes.c_void_p()
        if ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(guid), ctypes.byref(fac)):
            return out

        def call(obj, slot, *args):
            vt = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            types = [ctypes.c_void_p] + [type(a) if not isinstance(a, int) else wintypes.UINT
                                         for a in args]
            return ctypes.WINFUNCTYPE(ctypes.c_long, *types)(vt[slot])(obj, *args)

        i = 0
        while True:
            ad = ctypes.c_void_p()
            if call(fac, 12, i, ctypes.pointer(ad)):               # EnumAdapters1
                break
            d = _Desc()
            call(ad, 10, ctypes.pointer(d))                        # GetDesc1
            call(ad, 2)                                            # Release
            if not d.Flags & 2 and d.VendorId != 0x1414:           # fuera el emulado
                out.append({"index": i, "name": d.Description.strip(), "vendor": d.VendorId,
                            "mem": d.VideoMem, "integrated": d.VideoMem < 1 << 30})
            i += 1
        call(fac, 2)
    except Exception:  # noqa: BLE001
        pass
    seen, uniq = set(), []
    for g in sorted(out, key=lambda g: -g["mem"]):
        if g["name"] not in seen:
            seen.add(g["name"])
            uniq.append(g)
    return uniq


def short(name):
    for s in ("NVIDIA ", "GeForce ", "(R)", "(TM)", "(r)", "(tm)", "Graphics", "AMD "):
        name = name.replace(s, "")
    return " ".join(name.split())
