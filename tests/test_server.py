"""Run with:  python -m unittest discover tests"""
import hashlib
import http.client
import json
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import convert as conv
import get_tools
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

    def test_guide_melody(self):
        # 40 syllables sung on channel 1 (the guide), then a solo of the same instrument; channel 2 plays twice as many notes.
        track, velocities = b"", {"guide": [], "other": []}

        def note(delta, channel, kind):
            nonlocal track
            track += bytes([delta, 0x90 | channel, 60, 100])
            velocities[kind].append(len(track) - 1)
            track += bytes([0, 0x80 | channel, 60, 0])

        for i in range(40):
            track += b"\x00\xff\x05\x03la" + (b"\r" if i % 8 == 7 else b" ")
            note(0, 0, "guide")
            note(0, 1, "other")
            note(120, 1, "other")
            track += b"\x78\xff\x06\x00"
        track += b"\x9e\x00\xff\x06\x00"                           # 8 beats later
        for i in range(10):
            note(120, 0, "other")
        data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(track) + 4) + track + b"\x00\xff\x2f\x00"
        for source in (data, b"RIFF\x00\x00\x00\x00RMIDdata\x00\x00\x00\x00" + data):
            song = self.read(source)
            self.assertEqual(sorted(14 + 8 + p for p in velocities["guide"]), sorted(song.guide))
            self.assertEqual(sorted(14 + 8 + p for p in velocities["other"]), sorted(song.others))
            quiet = conv.silence(source, song.guide)
            self.assertEqual(({quiet[p] for p in song.guide}, {quiet[p] for p in song.others}), ({0}, {100}))
            self.assertEqual(conv.silence(source, ()), data)
        self.assertEqual(self.read(midi(["la "] * 10)).guide, set())    # too few syllables to be sure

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


class StoppableServer(server.Server):
    """Closing it also drops the open connections, as the end of the real process does.

    The plugin keeps its connection open, so a stopped server would go on answering it."""

    def __init__(self, *args):
        self.connections = set()
        super().__init__(*args)

    def process_request(self, request, client_address):
        self.connections.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        self.connections.discard(request)
        super().shutdown_request(request)

    def server_close(self):
        super().server_close()
        for connection in list(self.connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass                              # already closed by the other side

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), ConnectionError):     # expected when a connection is dropped
            super().handle_error(request, client_address)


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

        def fake_convert(source, output, sf2, cpus, encoder, job, guide):
            self.guide = guide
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
        self.http = StoppableServer(("127.0.0.1", port), server.make_handler(self.service))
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

    def test_tracks_do_not_change_after_a_conversion(self):
        before = self.call("GET", "/api/vdj/folder/all")[1]       # VirtualDJ may keep these fields for good
        self.assertEqual(self.call("GET", "/api/vdj/folder/ready")[1], b"")
        self.call("GET", "/api/vdj/stream/" + self.id("Waterloo"))
        self.assertIn(b"Waterloo", self.call("GET", "/api/vdj/folder/ready")[1])
        self.assertEqual(self.call("GET", "/api/vdj/folder/all")[1], before)

    def test_new_songs_are_read_before_they_are_listed(self):
        real = conv.read_song

        def slow(source):
            time.sleep(0.3)
            return real(source)

        with mock.patch.object(conv, "read_song", slow):
            (self.library / "Zucchero - Diamante.mid").write_bytes(midi(WORDS))
            self.service.scan()
            line = self.call("GET", "/api/vdj/search?q=diamante")[1].decode().split("\t")
            self.assertEqual((line[3] != "0", line[4]), (True, "With lyrics"))
            (self.library / "Zucchero - Baila.mid").write_bytes(midi(WORDS))
            with mock.patch.object(self.service, "read_now"), mock.patch.object(self.service, "_spawn"):      # not read in time: claim nothing
                self.service.scan()
                self.assertEqual(self.call("GET", "/api/vdj/search?q=baila")[1].decode().split("\t")[3:5], ["0", ""])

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

    def test_a_deck_sees_the_progress(self):
        def box(kind, data):
            return struct.pack(">I", len(data) + 8) + kind + data

        def video(position):
            index = box(b"stco", struct.pack(">III", 0, 1, position))
            return box(b"moov", box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", index))))) + box(b"mdat", b"music and words")

        plain = box(b"ftyp", b"isomxxxxisom") + video(0)
        plain = plain.replace(video(0), video(plain.index(b"music")))
        go, failing = threading.Event(), threading.Event()

        def slow_convert(source, output, *args):
            go.wait(10)
            if failing.is_set():
                raise RuntimeError("boom")
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(plain)

        for song in self.service.find():
            song.known, song.duration = False, 0                    # a large library, not read yet
        with mock.patch.object(conv, "convert", slow_convert):
            r, url = self.call("GET", "/api/vdj/stream/" + self.id("Waterloo"))
            path = "/" + url.decode().split("/", 3)[3]
            self.assertEqual((r.status, path.split("/")[1]), (200, "live"))
            c = http.client.HTTPConnection("127.0.0.1", self.http.server_address[1], timeout=20)
            self.addCleanup(c.close)
            c.request("GET", path)
            r = c.getresponse()
            data = r.read(2000)                                     # arrives before the video exists
            self.assertFalse(go.is_set())
            go.set()
            data += r.read()
            self.assertEqual(len(data), int(r.headers["Content-Length"]))
            kinds = [kind for kind, _, _ in server.live._boxes(data, 0, len(data))]
            self.assertEqual(kinds, [b"ftyp", b"free", b"moov", b"mdat", b"free"])
            at = data.index(b"stco") + 12
            self.assertEqual(data[struct.unpack(">I", data[at:at + 4])[0]:][:15], b"music and words")
            self.assertIn("/media/", self.call("GET", "/api/vdj/stream/" + self.id("Waterloo"))[1].decode())

            go.clear()
            failing.set()
            path = "/" + self.call("GET", "/api/vdj/stream/" + self.id("Innuendo"))[1].decode().split("/", 3)[3]
            threading.Timer(0.5, go.set).start()
            with self.assertRaises(http.client.IncompleteRead):
                self.call("GET", path)
            r, reason = self.call("GET", "/api/vdj/stream/" + self.id("Innuendo"))      # the second time it says why
            self.assertEqual((r.status, reason), (502, b"boom"))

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

    def test_only_our_videos_are_deleted(self):
        def box(kind, data):
            return struct.pack(">I", len(data) + 8) + kind + data

        root = Path(self.service.settings["videos"])
        ours = box(b"ftyp", b"isom") + box(b"moov", b"tags " + conv.MARK.encode()) + box(b"mdat", b"x" * 50)
        files = {"Italian/Mina - Città vuota.mp4": ours, "Old folder/gone.mp4": ours, "Playing.mp4": ours,
                 "Holiday.mp4": box(b"ftyp", b"isom") + box(b"moov", b"tags") + box(b"mdat", conv.MARK.encode()),
                 "Abba - Waterloo.mp4": b"not a video", "Italian/notes.txt": b"x"}
        for name, data in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(data)
        self.assertEqual(json.loads(self.call("GET", "/api/videos")[1]), {"count": 3, "bytes": 3 * len(ours)})
        self.assertEqual(self.call("POST", "/api/videos/clear", X_VDJ_Karaoke="0")[0].status, 403)
        with mock.patch.object(self.service, "_current", "a song"):
            self.assertEqual(self.call("POST", "/api/videos/clear")[0].status, 409)
        with open(root / "Playing.mp4", "rb"):
            result = json.loads(self.call("POST", "/api/videos/clear")[1])
        self.assertEqual(result, {"deleted": 2, "bytes": 2 * len(ours), "kept": 1})
        left = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
        self.assertEqual(left, ["Abba - Waterloo.mp4", "Holiday.mp4", "Italian", "Italian/notes.txt", "Playing.mp4"])

    def test_missing_paths_are_reported(self):
        def state():
            s = json.loads(self.call("GET", "/api/state")[1])
            return s["invalid"], s["problems"]

        self.assertEqual(state(), ([], []))
        with mock.patch.object(conv, "find_soundfont", lambda: None):
            self.service.settings.update(library="", videos="", soundfont="")
            invalid, problems = state()
            self.assertEqual(invalid, ["library", "videos", "soundfont"])
            self.assertTrue(all("not set" in p for p in problems))
            missing = str(self.library / "missing")
            self.service.settings.update(library=missing, videos=missing, soundfont=missing + ".sf2")
            invalid, problems = state()
            self.assertEqual(invalid, ["library", "soundfont"])                # the video folder is created when needed
            self.assertTrue(all("not available" in p for p in problems))

    def test_browse_window(self):
        release = threading.Event()

        def window(output, code=0):
            return mock.patch.object(server.subprocess, "Popen", return_value=mock.Mock(
                returncode=code, communicate=lambda: (release.wait(10), (output.encode(), b""))[1]))

        with window("C:\\Città"):
            answers = []
            first = threading.Thread(target=lambda: answers.append(self.call("POST", "/api/browse/library", {"current": "C:\\"})[1]))
            first.start()
            while not self.service._browse_lock.locked():
                time.sleep(0.01)
            self.assertEqual(self.call("POST", "/api/browse/videos")[0].status, 409)      # one window at a time
            release.set()
            first.join(10)
            self.assertEqual(json.loads(answers[0]), {"path": "C:\\Città"})
        with window(""):                                                                  # closed without a choice
            self.assertEqual(json.loads(self.call("POST", "/api/browse/soundfont")[1]), {"path": ""})
        with window("", code=1):
            r, data = self.call("POST", "/api/browse/library")
            self.assertEqual((r.status, b"Type the path" in data), (409, True))
        self.assertEqual(self.call("POST", "/api/browse/other")[0].status, 404)

    def test_settings_are_checked_and_saved(self):
        for bad in ({"library": "Z:\\missing"}, {"encoder": "magic"}, {"cpus": "many"}, {"guide": "loud"}, {"videos": "relative"}, {"soundfont": __file__}):
            self.assertEqual(self.call("POST", "/api/settings", bad)[0].status, 400, bad)
        self.assertEqual(self.call("POST", "/api/settings", {"encoder": "cpu", "cpus": 2})[0].status, 200)
        again = server.Service(self.service.data)
        self.assertEqual((again.settings["encoder"], again.settings["cpus"]), ("cpu", 2))


class ToolsTest(unittest.TestCase):
    def test_download(self):
        with tempfile.TemporaryDirectory() as t:
            base, archive = Path(t) / "app", Path(t) / "f.zip"
            base.mkdir()
            with zipfile.ZipFile(archive, "w") as z:
                for name in ("bin/ffmpeg.exe", "bin/ffplay.exe", "LICENSE"):
                    z.writestr("ffmpeg-x/" + name, "x")
            checksum, seen = hashlib.sha256(archive.read_bytes()).hexdigest(), []

            def source(sha256):
                return mock.patch.dict(get_tools.TOOLS, ffmpeg=get_tools.Tool("ffmpeg", archive.as_uri(), sha256, ("ffmpeg.exe", "LICENSE")))

            with source("wrong"), self.assertRaises(ValueError):
                get_tools.download("ffmpeg", base)
            self.assertEqual(list(base.iterdir()), [])                  # nothing is installed
            with source(checksum):
                get_tools.download("ffmpeg", base, seen.append)
            self.assertEqual(sorted(p.name for p in base.rglob("*") if p.is_file()), ["LICENSE", "ffmpeg.exe"])
            self.assertEqual(seen[-1], 100)

    def test_basic_soundfont(self):
        with tempfile.TemporaryDirectory() as t:
            base, source = Path(t) / "app", Path(t) / "General.sf3"
            base.mkdir()
            source.write_bytes(b"sound")
            tool = get_tools.Tool("a basic SoundFont", source.as_uri(), hashlib.sha256(b"sound").hexdigest())
            service = server.Service(Path(t) / "data")
            with mock.patch.object(conv, "BASE", base), mock.patch.object(conv, "BASIC_SOUNDFONT", base / "tools" / "soundfont"):
                with mock.patch.dict(get_tools.TOOLS, soundfont=tool):
                    get_tools.download("soundfont", base)
                self.assertEqual(service.soundfont().name, "General.sf3")
                self.assertTrue(service.state()["basicSoundfont"])
                (base / "own.sf2").touch()                              # the user's own one comes first
                self.assertEqual(service.soundfont().name, "own.sf2")
                self.assertFalse(service.state()["basicSoundfont"])
                with mock.patch.object(get_tools, "download") as download:
                    service._get_tool("soundfont")
                download.assert_not_called()

    def test_failure_is_shown(self):
        with tempfile.TemporaryDirectory() as t:
            service = server.Service(t)
            with mock.patch.object(conv, "find_tool", lambda name: None), self.assertLogs(server.log, "ERROR"), \
                    mock.patch.object(get_tools, "download", side_effect=OSError("no network")):
                service._prepare_tools()
                self.assertTrue(all("no network" in p for p in service.problems()[-2:]))
                self.assertTrue(service._probed.is_set())


class PluginInstallTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "VirtualDJ"
        self.home.mkdir()
        self.source = Path(temp.name) / "VDJ Karaoke.dll"
        self.target = self.home / "Plugins64" / "OnlineSources" / self.source.name

    def install(self, expected, home=True):
        with self.assertLogs(server.log, "INFO") as logs:
            server.install_plugin(self.home if home else None, self.source)
        self.assertIn(expected, logs.output[0])

    def test_copied_once_then_kept_up_to_date(self):
        self.install("build it first")
        self.source.write_bytes(b"one")
        self.install("plugin installed in")
        self.install("already installed")
        self.source.write_bytes(b"two")
        self.install("plugin updated in")
        self.assertEqual(self.target.read_bytes(), b"two")
        self.assertEqual(len(list(self.target.parent.iterdir())), 1)       # nothing left behind

    def test_problems_do_not_stop_the_service(self):
        self.source.write_bytes(b"one")
        self.install("VirtualDJ was not found", home=False)
        self.install("plugin installed in")
        self.source.write_bytes(b"two")
        with mock.patch.object(server.os, "replace", side_effect=PermissionError):      # VirtualDJ is using it
            self.install("close VirtualDJ")
        self.assertEqual(self.target.read_bytes(), b"one")
        self.assertEqual(len(list(self.target.parent.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
