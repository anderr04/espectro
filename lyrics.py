"""Letras para el karaoke: un .lrc junto a la canción o, con permiso, LRCLIB.

A internet solo sale lo que hace falta para buscar (artista, título, álbum y
duración), y solo si el usuario lo ha permitido: lo comprueba `search`, no la
ventana.
"""

import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

import player

API = "https://lrclib.net/api/"
CLOSE = 3.0                    # s de diferencia de duración para fiarse de los tiempos
FAR = 15.0                     # con más, es otra versión: no vale
STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
NOISE = re.compile(r"\s*[(\[][^)\]]*\b(official|oficial|video|vídeo|audio|lyrics?|letra|visuali[sz]er|hd|hq|4k)\b[^)\]]*[)\]]", re.I)


# ---------------------------------------------------------------- formato LRC

def parse(text):
    """→ {"synced": bool, "lines": [[segundos o None, texto], …]}."""
    timed, plain, shift = [], [], 0.0
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        raw = raw.strip().lstrip("\ufeff")
        m = re.fullmatch(r"\[offset:\s*([+-]?\d+)\s*\]", raw, re.I)
        if m:
            shift = int(m[1]) / 1000               # positivo = la letra sale antes
            continue
        times, rest = [], raw
        while m := STAMP.match(rest):
            times.append(int(m[1]) * 60 + int(m[2]) + (float("0." + m[3]) if m[3] else 0.0))
            rest = rest[m.end():].lstrip()
        rest = re.sub(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>\s*", "", rest).strip()     # tiempos por palabra
        if times:
            timed += [[t, rest] for t in times]
        elif not re.fullmatch(r"\[[a-z#]+:.*\]", raw, re.I):
            plain.append([None, raw])
    if timed:
        timed = [[round(max(0.0, t - shift), 3), s] for t, s in sorted(timed, key=lambda x: x[0])]
        return {"synced": True, "lines": timed}
    while plain and not plain[-1][1]:
        plain.pop()
    return {"synced": False, "lines": plain}


def read(path):
    """Un .lrc puede venir en cualquier codificación."""
    with open(path, "rb") as f:
        raw = f.read(1 << 20)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def beside(song):
    """El .lrc con el mismo nombre que la canción, o None."""
    base = os.path.splitext(song)[0]
    for ext in (".lrc", ".LRC", ".Lrc"):
        if os.path.isfile(base + ext):
            return base + ext
    return None


# ---------------------------------------------------------------- qué buscar

def guess(song):
    """Artista, título y álbum: de las etiquetas o, si faltan, del nombre del archivo."""
    t = player.tags(song)
    artist, title = t["artist"], NOISE.sub("", t["title"]).strip()
    if not artist:
        title = re.sub(r"^\d{1,3}\s*[-._]\s+", "", title)
        m = re.match(r"(.+?)\s+[-–—]\s+(.+)", title)
        if m:
            artist, title = m[1].strip(), m[2].strip()
    return {"artist": artist, "title": title, "album": t["album"]}


def plain(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return " ".join(re.findall(r"\w+", "".join(c for c in s if not unicodedata.combining(c))))


def best(found, title, seconds):
    """La letra que mejor cuadra: antes una sincronizada, y luego la de duración más parecida."""
    want, ok = plain(re.sub(r"\s*[(\[].*", "", title)) or plain(title), []
    for r in found:
        name = plain(f"{r.get('trackName') or r.get('name') or ''}")
        gap = abs(float(r.get("duration") or 0) - seconds) if seconds else 0.0
        if want in name and gap <= FAR and (r.get("syncedLyrics") or r.get("plainLyrics") or r.get("instrumental")):
            ok.append((not r.get("syncedLyrics"), round(gap, 1), len(name), r))
    return min(ok, key=lambda x: x[:3])[3] if ok else None


# ---------------------------------------------------------------- LRCLIB

class Offline(Exception):
    pass


def ask(what, **params):
    url = API + what + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v})
    req = urllib.request.Request(url, headers={"User-Agent": "Espectro"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return json.loads(r.read(8 << 20))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise Offline(f"LRCLIB ha respondido con un error ({e.code})") from e
    except (OSError, ValueError) as e:
        raise Offline("no se puede conectar con LRCLIB") from e


def online(artist, title, album="", seconds=0.0):
    """Busca en LRCLIB. → letra como en `parse` + avisos, o None."""
    r = ask("get", artist_name=artist, track_name=title, album_name=album, duration=round(seconds) or None) if artist else None
    if not r or not r.get("syncedLyrics"):
        found = ask("search", track_name=title, artist_name=artist) or []
        if not best(found, title, seconds) and artist:
            found = ask("search", q=f"{artist} {title}") or []
        r = best(([r] if r else []) + found, title, seconds)
    if not r:
        return None
    if r.get("instrumental") and not (r.get("syncedLyrics") or r.get("plainLyrics")):
        return {"synced": False, "lines": [], "warn": "Es un tema instrumental"}
    out = parse(r.get("syncedLyrics") or r["plainLyrics"])
    gap = abs(float(r.get("duration") or 0) - seconds) if seconds else 0
    if out["synced"] and gap > CLOSE:
        out["warn"] = f"La letra es de una versión que dura {gap:.0f} s distinta: puede hacer falta ajustar el desfase"
    out["found"] = f"{r.get('artistName', '')} – {r.get('trackName', '')}"
    return out


# ---------------------------------------------------------------- por canción

class Lyrics:
    """Letra y desfase de cada canción, guardados con la caché del karaoke."""

    def __init__(self, cache):
        self.cache = cache

    def saved(self, key):
        try:
            with open(self.cache.file(key, ".letra"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save(self, key, **kw):
        os.makedirs(self.cache.folder, exist_ok=True)
        self.cache.write(self.cache.file(key, ".letra"), {**self.saved(key), **kw})

    def load(self, song):
        """Lo que hay sin salir a internet: el .lrc manda sobre lo guardado."""
        key = self.cache.key(song)
        old, near = self.saved(key), beside(song)
        out = {"source": "", "synced": False, "lines": []}
        if near:
            try:
                out = {**parse(read(near)), "source": "archivo"}
            except OSError:
                pass
        if not out["lines"] and old.get("lyrics"):
            out = {**old["lyrics"], "source": "LRCLIB"}
        return {**out, "offset": old.get("offset", 0.0), "allowed": self.cache.settings().get("lrclib"),
                "query": guess(song)}

    def order(self, song, msg):
        """Órdenes de la ventana: permiso, búsqueda y desfase."""
        key = self.cache.key(song)
        if "allow" in msg:
            self.cache.settings(lrclib=bool(msg["allow"]))
        if "offset" in msg:
            self.save(key, offset=round(min(60.0, max(-60.0, float(msg["offset"]))), 2))
        if "search" in msg:
            if not (self.cache.settings().get("lrclib") or msg.get("once") is True):
                return {"error": "sin permiso para buscar en internet"}
            q = msg["search"]
            t = time.monotonic()
            try:
                got = online(str(q["artist"])[:200].strip(), str(q["title"])[:200].strip(), str(q.get("album") or "")[:200],
                             float(q.get("seconds") or 0))
            except Offline as e:
                return {"error": str(e)}
            print(f"karaoke: LRCLIB, {'encontrada' if got else 'nada'} en {time.monotonic() - t:.1f} s", flush=True)
            if not got:
                return {"error": "no está en LRCLIB"}
            self.save(key, lyrics=got)
        return self.load(song)

    def clear(self, keep=None):
        try:
            for n in os.listdir(self.cache.folder):
                if n.endswith(".letra") and n[:-6] != keep:
                    os.remove(os.path.join(self.cache.folder, n))
        except OSError:
            pass
