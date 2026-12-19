"""Archivos de música abiertos con Espectro: lista, etiquetas y envío por HTTP.

El sonido lo reproduce la propia ventana (<audio>), así que llega al
visualizador por el mismo camino que cualquier otra música del PC.
Los archivos se sirven con un identificador al azar, nunca por su ruta: por
HTTP solo se puede pedir lo que el usuario ha abierto.
"""

import ctypes
import functools
import os
import re
import secrets
import threading
import time

TYPES = {".mp3": "audio/mpeg", ".flac": "audio/flac", ".wav": "audio/wav", ".m4a": "audio/mp4",
         ".aac": "audio/aac", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg",
         ".weba": "audio/webm"}
MAX_ITEMS = 5000


def is_audio(path):
    return os.path.splitext(path)[1].lower() in TYPES


def _order(a, b):
    """Mismo orden que el Explorador (2 antes que 10)."""
    return ctypes.windll.shlwapi.StrCmpLogicalW(ctypes.c_wchar_p(a), ctypes.c_wchar_p(b))


def songs_in(folder):
    try:
        with os.scandir(folder) as it:
            names = [e.name for e in it if is_audio(e.name) and e.is_file()]
    except OSError:
        return []
    return [os.path.join(folder, n) for n in sorted(names, key=functools.cmp_to_key(_order))][:MAX_ITEMS]


class Library:
    def __init__(self):
        self.lock = threading.Lock()
        self.ids, self.paths = {}, {}         # ruta → id, id → ruta
        self.items, self.index = [], 0
        self.chosen, self.last = [], -1e9     # lo abierto a mano en la última tanda
        self.pending = False                  # hay algo por empezar a sonar

    def _id(self, path):
        if path not in self.ids:
            self.ids[path] = k = secrets.token_urlsafe(12)
            self.paths[k] = path
        return self.ids[path]

    def open(self, paths):
        """Un archivo → suena y la lista es su carpeta. Varios (o uno detrás de
        otro: el Explorador lanza la app una vez por archivo) → solo esos."""
        new = []
        for p in paths:
            p = os.path.abspath(p)
            if os.path.isdir(p):
                new += songs_in(p)
            elif is_audio(p) and os.path.isfile(p):
                new.append(p)
        if not new:
            return False
        with self.lock:
            now = time.monotonic()
            burst = now - self.last < 2.0 and len(paths) == 1
            self.last = now
            if burst:
                first = self.chosen[0]
                self.chosen += [p for p in new if p not in self.chosen]
                tracks = sorted(self.chosen, key=functools.cmp_to_key(_order))
                start = first
            else:
                self.chosen, start, self.pending = list(new), new[0], True
                tracks = new
                if len(new) == 1:
                    tracks = songs_in(os.path.dirname(new[0]))
                    if start not in tracks:
                        tracks = new
            self.items = tracks[:MAX_ITEMS]
            self.index = self.items.index(start) if start in self.items else 0
            return True

    def message(self, take):
        """Estado para la ventana; con take=True le toca a ella empezar."""
        with self.lock:
            play = take and self.pending
            if play:
                self.pending = False
            return {"type": "playlist", "index": self.index, "play": play,
                    "items": [[self._id(p), os.path.splitext(os.path.basename(p))[0]] for p in self.items]}

    def path(self, key):
        return self.paths.get(key)


def tags(path):
    """Título, artista, álbum y si tiene portada. Nunca falla."""
    out = {"title": os.path.splitext(os.path.basename(path))[0], "artist": "", "album": "", "cover": False}
    try:
        from tinytag import TinyTag
        t = TinyTag.get(path, image=True)
        out["title"] = (t.title or "").strip() or out["title"]
        out["artist"] = (t.artist or "").strip()
        out["album"] = (t.album or "").strip()
        out["cover"] = t.images.any is not None or _folder_cover(path) is not None
    except Exception:  # noqa: BLE001
        out["cover"] = _folder_cover(path) is not None
    return out


def _folder_cover(path):
    d = os.path.dirname(path)
    for n in ("cover.jpg", "folder.jpg", "front.jpg", "cover.png", "folder.png"):
        f = os.path.join(d, n)
        if os.path.isfile(f):
            return f
    return None


def cover(path):
    """(tipo, bytes) de la portada, o None."""
    data = None
    try:
        from tinytag import TinyTag
        im = TinyTag.get(path, image=True).images.any
        data = im.data if im else None
    except Exception:  # noqa: BLE001
        pass
    if not data:
        f = _folder_cover(path)
        if not f or os.path.getsize(f) > 20 << 20:
            return None
        with open(f, "rb") as fh:
            data = fh.read()
    for head, kind in ((b"\xff\xd8", "image/jpeg"), (b"\x89PNG", "image/png"), (b"GIF8", "image/gif")):
        if data.startswith(head):
            return kind, data
    return ("image/webp", data) if data[8:12] == b"WEBP" else None


def send_file(handler, path):
    """Envía el archivo respetando Range (hace falta para saltar en el tema)."""
    try:
        f = open(path, "rb")
    except OSError:
        handler.send_error(404)
        return
    with f:
        size = os.fstat(f.fileno()).st_size
        a, b, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", handler.headers.get("Range", "").strip())
        if m and (m[1] or m[2]):
            if m[1]:
                a, b = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
            else:
                a = max(0, size - int(m[2]))
            if a > b:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            code = 206
        handler.send_response(code)
        handler.send_header("Content-Type", TYPES.get(os.path.splitext(path)[1].lower(), "audio/mpeg"))
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Length", str(max(0, b - a + 1)))
        if code == 206:
            handler.send_header("Content-Range", f"bytes {a}-{b}/{size}")
        handler.end_headers()
        f.seek(a)
        left = b - a + 1
        try:
            while left > 0:
                part = f.read(min(left, 1 << 17))
                if not part:
                    break
                handler.wfile.write(part)
                left -= len(part)
        except OSError:
            pass                              # la ventana ha cortado: normal al saltar
