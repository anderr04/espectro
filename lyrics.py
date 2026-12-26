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
from concurrent.futures import ThreadPoolExecutor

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


def core(s):
    """Sin lo que va entre paréntesis: «Aserejé (The Ketchup Song) [Spanish Version]» → «Aserejé»."""
    return re.sub(r"\s*[(\[][^)\]]*[)\]]", "", s).strip() or s


SPANISH = set("que de la el y en los se por con una un su para del las no es mi tu me te lo le mas como pero ya si yo".split())
ENGLISH = set("the and you to a i in of it that is my on for your he she we be with all this but so are at".split())


def language(text):
    """"es", "en" o "" si no está claro."""
    words = plain(text).split()
    es, en = sum(w in SPANISH for w in words), sum(w in ENGLISH for w in words)
    lean = (es - en) / (es + en + 1)
    return "es" if lean > 0.2 else "en" if lean < -0.2 else ""


def rank(found, artist, title, seconds):
    """Letras distintas que pueden ser la de esta canción, la más probable primero.
    Artista y título pueden venir cambiados de orden, y en LRCLIB una «versión en
    español» puede llevar la letra en inglés: por eso se mira el idioma del texto."""
    names = f"{artist} {title}"
    want = "es" if re.search("spanish|español|castellano", names, re.I) else "en" if re.search("english|inglés", names, re.I) else ""
    mine, ok, seen = set(plain(core(artist) + " " + core(title)).split()), [], set()
    for r in found:
        text = r.get("syncedLyrics") or r.get("plainLyrics") or ""
        gap = abs(float(r.get("duration") or 0) - seconds) if seconds else 0.0
        theirs = set(plain(f"{r.get('artistName') or ''} {r.get('trackName') or r.get('name') or ''}").split())
        match = len(mine & theirs) / max(1, len(mine))
        if r.get("id") in seen or gap > FAR or match < 0.6 or not (text or r.get("instrumental")):
            continue
        seen.add(r.get("id"))
        ok.append(((not r.get("syncedLyrics"), bool(want) and language(text) != want, gap > CLOSE, -match, gap), r, set(plain(text).split())))
    ok.sort(key=lambda x: x[0])
    out = []
    for _, r, words in ok:                         # muchas son la misma con otra errata
        if not any(len(words & w) >= 0.6 * len(words | w) for _, w in out):
            out.append((r, words))
    return [r for r, _ in out[:6]]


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
    """Busca en LRCLIB. → letras posibles como en `parse`, la más probable primero."""
    a, t = core(artist), core(title)
    asks = [("search", {"track_name": t, "artist_name": a}), ("search", {"q": f"{a} {t}".strip()})]
    if artist:
        asks += [("get", {"artist_name": artist, "track_name": title, "album_name": album, "duration": round(seconds) or None}),
                 ("search", {"track_name": a, "artist_name": t})]       # «Título - Artista»
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda x: ask(x[0], **x[1]), asks))
    found = [r for g in got if g for r in (g if isinstance(g, list) else [g])]
    out = []
    for r in rank(found, artist, title, seconds):
        x = parse(r.get("syncedLyrics") or r.get("plainLyrics") or "")
        gap = abs(float(r.get("duration") or 0) - seconds) if seconds else 0
        if not x["lines"]:
            x["warn"] = "Es un tema instrumental"
        elif x["synced"] and gap > CLOSE:
            x["warn"] = f"La letra es de una versión que dura {gap:.0f} s distinta: puede hacer falta ajustar el desfase"
        out.append({**x, "found": f"{r.get('artistName') or ''} – {r.get('trackName') or ''}", "album": r.get("albumName") or ""})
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
        options = old.get("options") or []
        if not out["lines"] and options:
            out = {**options[min(old.get("choice", 0), len(options) - 1)], "source": "LRCLIB"}
        # para elegir otra basta con cómo empieza cada una
        heads = [{"found": o["found"], "album": o["album"], "synced": o["synced"],
                  "start": [t for _, t in o["lines"] if t][:3]} for o in options]
        return {**out, "options": heads, "choice": old.get("choice", 0), "offset": old.get("offset", 0.0), "allowed": self.cache.settings().get("lrclib"),
                "query": guess(song)}

    def order(self, song, msg):
        """Órdenes de la ventana: permiso, búsqueda, elegir otra letra y desfase."""
        key = self.cache.key(song)
        if "allow" in msg:
            self.cache.settings(lrclib=bool(msg["allow"]))
        if "offset" in msg:
            self.save(key, offset=round(min(60.0, max(-60.0, float(msg["offset"]))), 2))
        if "choose" in msg and 0 <= int(msg["choose"]) < len(self.saved(key).get("options") or []):
            self.save(key, choice=int(msg["choose"]), offset=0.0)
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
            self.save(key, options=got, choice=0)
        return self.load(song)

    def clear(self, keep=None):
        try:
            for n in os.listdir(self.cache.folder):
                if n.endswith(".letra") and n[:-6] != keep:
                    os.remove(os.path.join(self.cache.folder, n))
        except OSError:
            pass
