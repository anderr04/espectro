"""Pruebas del karaoke sin modelo ni gráfica:  python -m unittest discover tests"""

import os
import sys
import tempfile
import time
import unittest
import wave
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import hardware  # noqa: E402
import karaoke  # noqa: E402

SR = karaoke.SR


class Net:
    """Red de mentira: la "voz" es `f` veces la entrada."""

    def __init__(self, f=0.5, n=8192, fail=None, delay=0.0):
        self.f, self.n, self.fail, self.delay, self.calls = f, n, fail, delay, 0

    def __call__(self, x, tail):
        self.calls += 1
        time.sleep(self.delay)
        if self.fail and self.calls >= self.fail:
            raise RuntimeError("887A0005 device removed")
        return np.stack([x * self.f, x * (1 - self.f), x * 0, x * 0]).astype(np.float32)


def song(seconds, peak=0.9, seed=0):
    x = np.random.default_rng(seed).normal(0, 0.2, (2, int(SR * seconds))).astype(np.float32)
    return x * (peak / np.abs(x).max())


def read(path):
    with wave.open(path, "rb") as w:
        assert w.getparams()[:3] == (4, 2, SR)
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 4).T.astype(np.int64)


class Separar(unittest.TestCase):
    def test_uniones_sin_salto(self):
        """Con una red lineal el resultado tiene que ser exacto en todas las muestras."""
        for total in (1, 100, 8192, 8193, 50_000):
            x = song(1)[:, :total]
            self.assertLess(np.abs(karaoke.separate(Net(), x) - x * 0.5).max(), 1e-6)

    def test_progreso_y_silencio(self):
        seen, net = [], Net()
        out = karaoke.separate(net, np.zeros((2, 30_000), np.float32), lambda i, n: seen.append(i / n))
        self.assertEqual((net.calls, seen[-1], float(np.abs(out).max())), (0, 1.0, 0.0))


class Guardar(unittest.TestCase):
    def check(self, mix, voice):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "a.wav")
            m = karaoke.save(f, mix, voice)
            q = read(f)
        self.assertLessEqual(np.abs(q).max(), 32767)
        back = (q[:2] + q[2:]) / 32767 / m["gain"]
        # base + voz = la canción, salvo medio escalón de 16 bits
        self.assertLessEqual(np.abs(back - mix).max(), 0.5001 / 32767 / m["gain"] + 1e-6)
        base = q[:2] / 32767 / m["gain"]
        self.assertLess(np.abs(base - (mix - voice)).max(), 1.01 / 32767 / m["gain"] + 1e-6)
        return m

    def test_base_por_encima_de_uno(self):
        mix = song(1, 0.99)
        m = self.check(mix, -0.6 * mix)            # base = 1,6 × mezcla
        self.assertGreater(m["peak_base"], 1.5)
        self.assertLess(m["gain"], 0.64)

    def test_cancion_que_ya_pasa_de_uno(self):     # los MP3 lo hacen al descodificar
        mix = song(1, 1.3)
        self.assertLess(self.check(mix, 0.5 * mix)["gain"], 0.77)

    def test_normal_y_silencio(self):
        self.assertEqual(self.check(song(1, 0.5), song(1, 0.3, 1))["gain"], 1.0)
        self.check(np.zeros((2, 100), np.float32), np.zeros((2, 100), np.float32))


GPU = [{"index": 0, "name": "RTX", "vendor": 0x10DE, "mem": 8 << 30, "integrated": False}]
IGPU = [{"index": 0, "name": "Iris", "vendor": 0x8086, "mem": 1 << 27, "integrated": True}]


class Motor(unittest.TestCase):
    def pick(self, gpu, cfg=None, cards=GPU, cpu_delay=0.03):
        said, built = [], []

        def build(c):
            built.append(c["engine"])
            if c["engine"] == "cpu":
                return Net(delay=cpu_delay)
            if isinstance(gpu, Exception):
                raise gpu
            return gpu
        e = karaoke.Engine(build, cards, cfg or {}, song(0.2)[:, :8192], lambda k, **kw: said.append((k, kw)))
        return e, said, built

    def test_valida_contra_el_procesador(self):
        e, said, built = self.pick(Net())
        self.assertEqual((e.choice["engine"], built), ("dml", ["dml", "cpu"]))
        self.assertIn("ok", [k for k, _ in said])

    def test_ya_validada_no_repite(self):
        tag = karaoke.candidates(GPU, {})[0][0]
        e, _, built = self.pick(Net(), {"ok": {tag: {"cpu": 1.0}}})
        self.assertEqual((e.choice["engine"], built), ("dml", ["dml"]))

    def test_resultado_incorrecto(self):
        e, said, _ = self.pick(Net(0.55))
        self.assertEqual(e.choice["engine"], "cpu")
        self.assertIn("bad", [k for k, _ in said])
        self.assertTrue(any("incorrecto" in kw.get("text", "") for _, kw in said))

    def test_no_cabe_en_memoria(self):
        e, said, _ = self.pick(RuntimeError("8007000E Not enough memory"))
        self.assertEqual(e.choice["engine"], "cpu")
        self.assertTrue(any("no cabe" in kw.get("text", "") for _, kw in said))
        self.assertNotIn("bad", [k for k, _ in said])      # puede ser pasajero

    def test_mas_lenta(self):
        e, _, _ = self.pick(Net(delay=0.05), cpu_delay=0.01)
        self.assertEqual(e.choice["engine"], "cpu")

    def test_integrada_que_no_compensa_no_se_repite(self):
        """En un portátil, probarla con cada canción costaría un par de minutos."""
        for gpu in (Net(delay=0.05), RuntimeError("no compila")):
            e, said, _ = self.pick(gpu, cards=IGPU, cpu_delay=0.01)
            self.assertEqual(e.choice["engine"], "cpu")
            bad = {kw["tag"]: 1 for k, kw in said if k == "bad"}
            self.assertEqual(karaoke.candidates(IGPU, bad), [])

    def test_la_validacion_en_vivo_no_cuenta(self):
        """Las marcas del modo en vivo ("dml:RTX") no valen para la ventana larga."""
        e, _, built = self.pick(Net(), {"bad": {"dml:RTX": 1}, "ok": {"dml:RTX": {"cpu": 9}}})
        self.assertEqual((e.choice["engine"], built), ("dml", ["dml", "cpu"]))

    def test_intel_prueba_los_dos(self):
        self.assertEqual([c["engine"] for _, c in karaoke.candidates(IGPU, {})], ["ovgpu", "dml"])

    def test_falla_a_mitad(self):
        e, said, _ = self.pick(Net(fail=5))
        x = song(1)
        out = karaoke.separate(e, x)
        self.assertLess(np.abs(out - x * 0.5).max(), 1e-6)      # ni un hueco
        self.assertEqual(e.choice["engine"], "cpu")
        self.assertIn("gpufail", [k for k, _ in said])

    def test_se_arrastra(self):
        gpu = Net()
        e, _, _ = self.pick(gpu)
        gpu.delay = e.cpu_time * 2
        karaoke.separate(e, song(1))
        self.assertEqual(e.choice["engine"], "cpu")


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.c = karaoke.Cache(os.path.join(self.tmp.name, "k"))

    def add(self, key, kb, used):
        os.makedirs(self.c.folder, exist_ok=True)
        part = self.c.file(key, ".part")
        with open(part, "wb") as f:
            f.write(bytes(kb << 10))
        self.c.put(key, part, {"frames": (kb << 10) // 8})
        os.utime(self.c.file(key, ".json"), (used, used))

    def test_limite_y_uso(self):
        self.c.settings(limit_mb=1)
        for i, k in enumerate("abc"):
            self.add(k, 300, 1000 + i)
        self.assertIsNotNone(self.c.get("a"))      # recién usada: ya no es la más antigua
        self.add("d", 300, 2000)
        self.assertEqual({k for _, _, k in self.c.songs()}, {"a", "c", "d"})
        self.assertIsNone(self.c.get("b"))

    def test_borrar_respeta_la_que_suena(self):
        for k in "ab":
            self.add(k, 10, 1000)
        self.c.trim("a", 0)
        self.assertEqual([k for _, _, k in self.c.songs()], ["a"])

    def test_archivo_a_medias_no_vale(self):
        self.add("a", 10, 1000)
        os.truncate(self.c.file("a"), 100)
        self.assertIsNone(self.c.get("a"))

    def test_huella_por_contenido(self):
        a, b = (os.path.join(self.tmp.name, n) for n in ("a.mp3", "b.mp3"))
        for f in (a, b):
            with open(f, "wb") as h:
                h.write(b"x" * 100)
        self.assertEqual(self.c.key(a), self.c.key(b))


# --- procesos de mentira (arriba del todo para que "spawn" los encuentre)

def good(conn, pcm, frames, out, cfg, force):
    conn.send({"k": "engine", "engine": "cpu", "name": "CPU", "dedicated": False})
    for i in range(10):
        conn.send({"k": "progress", "value": (i + 1) / 10})
        time.sleep(0.03)
    x = np.fromfile(pcm, np.float32).reshape(2, -1)
    conn.send({"k": "done", "meta": karaoke.save(out, x, x * 0.5)})


def endless(conn, pcm, frames, out, cfg, force):
    conn.send({"k": "engine", "engine": "cpu", "name": "CPU", "dedicated": False})
    time.sleep(60)


def crash_on_gpu(conn, pcm, frames, out, cfg, force):
    if force == "cpu":
        return good(conn, pcm, frames, out, cfg, force)
    conn.send({"k": "trying", "tag": "1:dml:RTX"})
    time.sleep(0.1)
    os._exit(3)


def hang_on_gpu(conn, pcm, frames, out, cfg, force):
    if force == "cpu":
        return good(conn, pcm, frames, out, cfg, force)
    conn.send({"k": "trying", "tag": "1:ovgpu:Intel(R) Iris(R) Xe Graphics"})
    time.sleep(60)


class Trabajo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(hardware, "DATA", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.file = os.path.join(self.tmp.name, "tema.mp3")
        with open(self.file, "wb") as f:
            f.write(b"tema")
        self.rests, self.live, self.calls = [], {"state": "ready", "engine": "cpu"}, []

    def make(self, target):
        k = karaoke.Karaoke(SimpleNamespace(path=lambda i: self.file if i in ("1", "2") else None),
                            os.path.join(self.tmp.name, "k"), lambda: self.live, self.rests.append,
                            lambda: self.calls.append("after"), lambda: self.calls.append("relaunch"), target)
        self.addCleanup(k.stop)
        return k

    def go(self, k, song_id="1", epoch=None):
        os.makedirs(k.cache.folder, exist_ok=True)
        pcm = k.cache.file(f"x{time.monotonic_ns()}", ".pcm")
        song(0.5).tofile(pcm)
        return pcm, k.start(song_id, pcm, SR // 2, k.epoch if epoch is None else epoch)

    def wait(self, k, *states, seconds=20):
        end = time.monotonic() + seconds
        while k.state("1")["state"] not in states and time.monotonic() < end:
            time.sleep(0.02)
        return k.state("1")

    def idle(self, k):
        end = time.monotonic() + 10
        while time.monotonic() < end and [f for f in os.listdir(k.cache.folder) if f.endswith((".pcm", ".part"))]:
            time.sleep(0.02)

    def test_completo(self):
        k = self.make(good)
        pcm, _ = self.go(k)
        s = self.wait(k, "ready", "error")
        self.assertEqual(s["state"], "ready", s)
        self.idle(k)
        self.assertFalse(os.path.exists(pcm))
        self.assertEqual(self.rests, [True, False])        # descansa y vuelve

    def test_cancelar_reanuda_y_limpia(self):
        k = self.make(endless)
        self.go(k)
        self.wait(k, "separando")
        proc = k.job.proc
        k.stop()
        proc.join(5)
        self.assertFalse(proc.is_alive())
        self.assertEqual(self.rests, [True, False])
        self.idle(k)
        self.assertEqual([f for f in os.listdir(k.cache.folder) if not f.endswith(".json")], [])

    def test_cancelado_mientras_llegaba(self):
        k = self.make(good)
        old = k.epoch
        k.stop()
        self.assertFalse(self.go(k, epoch=old)[1])
        self.assertIsNone(k.job)

    def test_con_grafica_dedicada_la_ia_en_vivo_sigue(self):
        self.live = {"state": "ready", "engine": "dml", "integrated": False}
        k = self.make(good)
        self.go(k)
        self.wait(k, "ready", "error")
        self.idle(k)
        self.assertEqual(self.rests, [True, False])        # solo mientras se prueba el motor
        time.sleep(0.2)
        self.assertEqual(self.calls, ["after"])            # y al final vuelve a medir su retraso

    def test_grafica_que_no_acaba_de_arrancar(self):
        with mock.patch.object(karaoke, "TRY_MAX", 1.5):
            k = self.make(hang_on_gpu)
            self.go(k)
            time.sleep(1)
            self.assertEqual(k.state("1")["trying"], "Intel Iris Xe")
            s = self.wait(k, "ready", "error")
        self.assertEqual(s["state"], "ready", s)
        self.assertIn("tarda demasiado", s["warn"])
        self.assertIn("1:ovgpu:Intel(R) Iris(R) Xe Graphics", k.cache.settings()["bad"])
        self.assertEqual(self.calls, [])                   # nada que proteger en la IA en vivo

    def test_driver_que_tumba_el_proceso(self):
        hardware.save_config(bad=["viejo"], choices={"a": 1})
        k = self.make(crash_on_gpu)
        self.go(k)
        time.sleep(1)
        hardware.save_config(bad=["dml:RTX", "viejo"], choices={})   # la IA en vivo, contagiada
        s = self.wait(k, "ready", "error")
        self.assertEqual(s["state"], "ready", s)
        self.assertIn("procesador", s["warn"])
        self.assertIn("1:dml:RTX", k.cache.settings()["bad"])
        time.sleep(3.5)
        cfg = hardware.load_config()
        self.assertEqual((cfg["bad"], cfg["choices"], self.calls), (["viejo"], {"a": 1}, ["relaunch"]))


if __name__ == "__main__":
    unittest.main()
