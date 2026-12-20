"""Run with:  python -m unittest discover tests"""
import http.client
import json
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import convert as conv
import server


def midi(words, kind=5, tempo=500000):
    """One-track MIDI file, 480 ticks per beat, one word and one note per beat."""
    track = b"\x00\xff\x51\x03" + tempo.to_bytes(3, "big")
    for w in words:
        data = w.encode("cp1252")
        track += b"\x00\xff" + bytes([kind, len(data)]) + data + b"\x00\x90\x3c\x64" + b"\x83\x60\x80\x3c\x00"
    track += b"\x00\xff\x2f\x00"
    return b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(track)) + track


WORDS = ["All rights reserved\r"] + [w for n in range(6) for w in (f"cit", f"tà{n} ", "bella\r")]


class ConvertTest(unittest.TestCase):
    def read(self, data):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.mid"
            f.write_bytes(data)
            return conv.read_song(f)

    def test_lyrics_timing_accents_and_credits(self):
        song = self.read(midi(WORDS))
        self.assertEqual(len(song.lines), 6)
        self.assertEqual("".join(s.text for s in song.lines[0]), "città0 bella")
        self.assertAlmostEqual(song.lines[0][0].start, 0.5)
        self.assertAlmostEqual(song.duration, len(WORDS) * 0.5 + conv.TAIL)

    def test_kar_text_events_with_slashes(self):
        song = self.read(midi(["@Ttitle", "\\One ", "two", "/three ", "four"] + ["/x"] * 10, kind=1))
        self.assertEqual(["".join(s.text for s in r) for r in song.lines[:2]], ["One two", "three four"])

    def test_bad_files(self):
        with self.assertRaises(ValueError):
            self.read(b"not midi at all")
        self.read(midi(WORDS)[:-20])              # truncated: still readable

    def test_same_name_different_type(self):
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / "Song.mid", Path(t) / "Song.kar"
            a.touch()
            self.assertEqual(conv.video_name(a), "Song.mp4")
            b.touch()
            self.assertNotEqual(conv.video_name(a), conv.video_name(b))

    def test_cancel_stops_a_running_tool(self):
        job = conv.Job()
        threading.Timer(0.5, job.cancel).start()
        started = time.monotonic()
        with self.assertRaises(conv.Cancelled):
            job.run([sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertLess(time.monotonic() - started, 10)


class ServerBase(unittest.TestCase):
    def setUp(self, port=0):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.library = root / "songs"
        (self.library / "Italian").mkdir(parents=True)
        for name in ("Italian/Mina - Città vuota.mid", "Abba - Waterloo.kar", "Queen - Innuendo.mid"):
            (self.library / name).write_bytes(midi(WORDS))
        (self.library / "notes.txt").write_text("x")
        (root / "a.sf2").touch()

        self.order, self.slow = [], set()

        def fake_convert(source, output, sf2, cpus, encoder, job):
            self.order.append(source.stem)
            if source.stem in self.slow:
                for _ in range(200):
                    if job.cancelled:
                        raise conv.Cancelled()
                    time.sleep(0.02)
            if source.stem == "broken":
                raise RuntimeError("boom")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(bytes(range(256)) * 4)

        for name, value in (("convert", fake_convert), ("encoder_works", lambda name: False), ("limit_cpus", lambda n: [0]),
                            ("find_tool", lambda name: name)):
            patch = mock.patch.object(conv, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.service = server.Service(root / "data")
        self.service.settings.update(library=str(self.library), videos=str(root / "videos"), soundfont=str(root / "a.sf2"))
        self.service.scan()
        self.service._threads = [self.service._spawn(self.service._work)]
        self.service._spawn(self.service._probe_encoders)
        self.addCleanup(self.service.stop)
        self.http = server.Server(("127.0.0.1", port), server.make_handler(self.service))
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def call(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.http.server_address[1], timeout=20)
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        if method == "POST":
            headers.setdefault("X-VDJ-Karaoke", "1")
        c.request(method, path, json.dumps(body or {}) if method == "POST" else None, headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def id(self, title):
        return next(s.id for s in self.service.songs.values() if s.title == title)


class ServerTest(ServerBase):
    def test_plugin_lists(self):
        folders = [line.split("\t") for line in self.call("GET", "/api/vdj/folders")[1].decode().splitlines()]
        self.assertEqual([f[1] for f in folders], ["All songs", "Ready to play", "Italian"])
        tracks = [line.split("\t") for line in self.call("GET", "/api/vdj/folder/all")[1].decode().splitlines()]
        self.assertEqual([t[2] for t in tracks], ["Abba", "Mina", "Queen"])
        self.assertTrue(all(len(t) == 7 for t in tracks))
        inside = self.call("GET", "/api/vdj/folder/" + folders[2][0])[1].decode()
        self.assertIn("Città vuota", inside)
        self.assertNotIn("Waterloo", inside)
        self.assertIn("Città vuota", self.call("GET", "/api/vdj/search?q=citta%20MINA")[1].decode())

    def test_deck_load_and_ranges(self):
        song_id = self.id("Waterloo")
        r, url = self.call("GET", "/api/vdj/stream/" + song_id)
        self.assertEqual(r.status, 200)
        path = "/" + url.decode().split("/", 3)[3]
        whole = bytes(range(256)) * 4
        self.assertEqual(self.call("GET", path)[1], whole)
        for value, expected in (("bytes=0-", whole), ("bytes=10-19", whole[10:20]), ("bytes=-5", whole[-5:]), ("bytes=1000-9999", whole[1000:])):
            r, data = self.call("GET", path, Range=value)
            self.assertEqual((r.status, data), (206, expected), value)
        self.assertEqual(r.headers["Content-Range"], "bytes 1000-1023/1024")
        self.assertEqual(self.call("GET", path, Range="bytes=5000-")[0].status, 416)
        r, data = self.call("HEAD", path)
        self.assertEqual((r.headers["Content-Length"], data), ("1024", b""))
        self.call("GET", "/api/vdj/stream/" + song_id)
        self.assertEqual(self.order, ["Abba - Waterloo"])       # converted only once

    def test_deck_goes_ahead_of_the_batch(self):
        self.slow.add("Abba - Waterloo")
        self.call("POST", "/api/prepare")                        # Abba starts, the others wait
        while not self.order:
            time.sleep(0.01)
        self.assertEqual(self.call("GET", "/api/vdj/stream/" + self.id("Innuendo"))[0].status, 200)
        self.assertEqual(self.order[:2], ["Abba - Waterloo", "Queen - Innuendo"])
        self.slow.clear()
        for song in self.service.songs.values():
            self.assertTrue(self.service.wait(song.id, 10))
        self.assertEqual(self.order[2:], ["Abba - Waterloo", "Mina - Città vuota"])
        self.assertEqual({s["state"] for s in json.loads(self.call("GET", "/api/songs")[1])["songs"]}, {"ready"})

    def test_cancel_and_failure(self):
        self.slow.add("Abba - Waterloo")
        self.call("POST", "/api/prepare")
        self.call("POST", "/api/cancel")
        self.assertTrue(self.service.wait(self.id("Waterloo"), 5))
        self.assertIsNone(self.service.state()["current"])
        self.assertEqual(self.service.state()["queued"], 0)
        (self.library / "broken.mid").write_bytes(midi(WORDS))
        self.call("POST", "/api/rescan")
        r, data = self.call("GET", "/api/vdj/stream/" + self.id("broken"))
        self.assertEqual((r.status, data), (502, b"boom"))

    def test_outside_access_is_refused(self):
        self.assertEqual(self.call("GET", "/api/state", Host="evil.example")[0].status, 403)
        self.assertEqual(self.call("GET", "/api/state", Sec_Fetch_Site="cross-site")[0].status, 403)
        self.assertEqual(self.call("POST", "/api/cancel", **{"X-VDJ-Karaoke": "0"})[0].status, 403)
        self.assertEqual(self.call("GET", "/media/unknown/x.mp4")[0].status, 404)
        self.assertEqual(self.call("GET", "/../server.py")[0].status, 404)

    def test_settings_are_checked_and_saved(self):
        for bad in ({"library": "Z:\\missing"}, {"encoder": "magic"}, {"cpus": "many"}, {"videos": "relative"}, {"soundfont": __file__}):
            self.assertEqual(self.call("POST", "/api/settings", bad)[0].status, 400, bad)
        self.assertEqual(self.call("POST", "/api/settings", {"encoder": "cpu", "cpus": 2})[0].status, 200)
        again = server.Service(self.service.data)
        self.assertEqual((again.settings["encoder"], again.settings["cpus"]), ("cpu", 2))


if __name__ == "__main__":
    unittest.main()
