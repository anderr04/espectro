"""Letras: formato, .lrc junto a la canción, permiso y búsqueda (sin internet)."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import karaoke  # noqa: E402
import lyrics  # noqa: E402


class Formato(unittest.TestCase):
    def test_lrc(self):
        got = lyrics.parse("[ar:X]\n[00:12.50]Hola\n[00:05]Antes\n[01:02.345][00:20.1]Estribillo\n[00:15.00]\n")
        self.assertTrue(got["synced"])
        self.assertEqual(got["lines"], [[5.0, "Antes"], [12.5, "Hola"], [15.0, ""], [20.1, "Estribillo"], [62.345, "Estribillo"]])

    def test_offset_y_tiempos_por_palabra(self):
        got = lyrics.parse("[offset:+500]\r\n[00:10.00]<00:10.00> Una <00:10.50> dos\r\n[00:00.20]x")
        self.assertEqual(got["lines"], [[0.0, "x"], [9.5, "Una dos"]])

    def test_sin_tiempos(self):
        self.assertEqual(lyrics.parse("uno\n\ndos\n\n"), {"synced": False, "lines": [[None, "uno"], [None, ""], [None, "dos"]]})
        self.assertEqual(lyrics.parse("")["lines"], [])

    def test_codificaciones(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "a.lrc")
            for enc in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
                with open(f, "wb") as h:
                    h.write("[00:01.00]Corazón, ¿qué más?".encode(enc))
                self.assertEqual(lyrics.parse(lyrics.read(f))["lines"], [[1.0, "Corazón, ¿qué más?"]], enc)


class Nombre(unittest.TestCase):
    def check(self, name, artist, title, tag_artist="", tag_title=None):
        with mock.patch.object(lyrics.player, "tags", return_value={"title": tag_title or name, "artist": tag_artist, "album": ""}):
            q = lyrics.guess(name)
        self.assertEqual((q["artist"], q["title"]), (artist, title))

    def test_del_archivo(self):
        self.check("Calvin Harris & Disciples - How Deep Is Your Love", "Calvin Harris & Disciples", "How Deep Is Your Love")
        self.check("03 - Mecano - Hijo de la Luna (Official Video) [HD]", "Mecano", "Hijo de la Luna")
        self.check("Queen – Bohemian Rhapsody (Remastered 2011)", "Queen", "Bohemian Rhapsody (Remastered 2011)")
        self.check("grabación suelta", "", "grabación suelta")

    def test_de_las_etiquetas(self):
        self.check("pista", "Jay-Z", "99 Problems - Live", "Jay-Z", "99 Problems - Live")


def song(title, seconds, synced=True, **kw):
    return {"trackName": title, "artistName": "A", "duration": seconds,
            "syncedLyrics": "[00:01.00]hola" if synced else None, "plainLyrics": "hola", **kw}


class Eleccion(unittest.TestCase):
    def test_prefiere_sincronizada_y_duracion(self):
        r = [song("Tema", 200, False), song("Tema", 212), song("Tema (Live)", 203), song("Otra", 200)]
        self.assertEqual(lyrics.best(r, "Tema", 200)["duration"], 203)

    def test_otra_version_no_vale(self):
        self.assertIsNone(lyrics.best([song("Tema", 300)], "Tema", 200))

    def test_acentos_y_parentesis(self):
        self.assertIsNotNone(lyrics.best([song("Corazon Partio", 200)], "Corazón Partío (2008 Remaster)", 201))

    def test_avisa_si_la_duracion_no_cuadra(self):
        with mock.patch.object(lyrics, "ask", side_effect=lambda what, **k: None if what == "get" else [song("Tema", 208)]):
            self.assertIn("8 s", lyrics.online("A", "Tema", seconds=200)["warn"])

    def test_instrumental(self):
        with mock.patch.object(lyrics, "ask", side_effect=lambda what, **k: None if what == "get" else [
                song("Tema", 200, False, plainLyrics=None, instrumental=True)]):
            self.assertIn("instrumental", lyrics.online("A", "Tema", seconds=200)["warn"])


class Permiso(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.song = os.path.join(self.tmp.name, "A - Tema.mp3")
        with open(self.song, "wb") as f:
            f.write(b"x")
        self.cache = karaoke.Cache(os.path.join(self.tmp.name, "k"))
        self.ly = lyrics.Lyrics(self.cache)
        p = mock.patch.object(lyrics.urllib.request, "urlopen", side_effect=AssertionError("ha salido a internet"))
        self.net = p.start()
        self.addCleanup(p.stop)
        self.q = {"search": {"artist": "A", "title": "Tema", "seconds": 200}}

    def test_sin_permiso_no_sale_nada(self):
        self.assertIsNone(self.ly.load(self.song)["allowed"])
        self.assertIn("permiso", self.ly.order(self.song, self.q)["error"])
        self.ly.order(self.song, {"allow": False})
        self.assertIn("permiso", self.ly.order(self.song, {**self.q, "once": 1})["error"])
        self.net.assert_not_called()

    def test_una_vez_no_da_permiso_para_siempre(self):
        with mock.patch.object(lyrics, "ask", return_value=song("Tema", 200)):
            got = self.ly.order(self.song, {**self.q, "once": True})
        self.assertEqual((got["source"], got["synced"], got["allowed"]), ("LRCLIB", True, None))
        self.assertIn("permiso", self.ly.order(self.song, self.q)["error"])

    def test_el_lrc_manda_y_no_se_busca(self):
        with open(self.song[:-4] + ".lrc", "w", encoding="utf-8") as f:
            f.write("[00:02.00]mía")
        got = self.ly.load(self.song)
        self.assertEqual((got["source"], got["lines"]), ("archivo", [[2.0, "mía"]]))

    def test_desfase_se_guarda(self):
        self.ly.order(self.song, {"offset": -0.3})
        self.assertEqual(self.ly.load(self.song)["offset"], -0.3)
        self.ly.clear()
        self.assertEqual(self.ly.load(self.song)["offset"], 0.0)

    def test_sin_conexion(self):
        self.net.side_effect = OSError("sin red")
        self.assertIn("conectar", self.ly.order(self.song, {**self.q, "once": True})["error"])


if __name__ == "__main__":
    unittest.main()
