"""Run with:  python -m unittest discover tests"""
import ctypes
import hashlib
import http.client
import json
import os
import re
import socket
import struct
import subprocess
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


def box(kind, data):
    """Part of an MP4 file."""
    return struct.pack(">I", len(data) + 8) + kind + data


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

    def test_names(self):
        for name, expected in (("Mina - Città vuota", ("Mina", "Città vuota")), ("Il-mio-canto-libero", ("", "Il mio canto libero")),
                               ("Mina_-_Città_vuota", ("Mina", "Città vuota")), ("AC-DC - T.N.T.", ("AC-DC", "T.N.T.")), ("Mina - Il-cielo-in-una-stanza", ("Mina", "Il cielo in una stanza")),
                               ("Jean-Michel Jarre - Oxygène 4", ("Jean-Michel Jarre", "Oxygène 4")), ("Papaveri e-o papere", ("", "Papaveri e-o papere")),
                               ("7-e-40", ("", "7 e 40")), ("Coma_cose--Fiamme_Negli_Occhi", ("Coma cose", "Fiamme Negli Occhi")), ("Amara --Credo", ("Amara", "Credo")), ("Mariah-Carey--Without-you", ("Mariah Carey", "Without you")),
                               ("Sei-come un-juke-box", ("", "Sei come un juke box")), ("Casetta -in-Canada", ("", "Casetta in Canada")), ("Mix--", ("", "Mix")), ("---", ("", "---")), ("___", ("", "___"))):
            self.assertEqual(conv.split_name(name + ".mid"), expected)

    def test_same_name_different_type(self):
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / "Song.mid", Path(t) / "Song.kar"
            a.touch()
            self.assertEqual(conv.video_name(a), "Song.mp4")
            b.touch()
            self.assertNotEqual(conv.video_name(a), conv.video_name(b))

    def test_damaged_length_is_refused(self):
        data = midi(WORDS)
        with self.assertRaisesRegex(ValueError, "damaged"):
            self.read(data[:-4] + b"\xff\xff\xff\x7f\xff\x2f\x00")         # the end is 77 hours later

    def test_a_song_with_only_the_melody_is_heard(self):
        with tempfile.TemporaryDirectory() as t:
            source, job, sounding = Path(t) / "a.mid", mock.Mock(folder=Path(t)), []
            source.write_bytes(midi(["la "] * 40))
            song = conv.read_song(source)
            self.assertEqual((len(song.guide), len(song.others)), (40, 0))

            def synthesize(job, name, sf2, cpus):
                sounding.append(len(conv._read_events((job.folder / f"{name}.mid").read_bytes())[4]))
                return -20

            with mock.patch.object(conv, "_synthesize", synthesize):
                for guide in conv.GUIDE:
                    conv._render_audio(job, source, song, "a.sf2", 1, guide)
            self.assertEqual(sounding, [40] * 3)

    def test_an_incomplete_ffmpeg_is_not_used(self):
        for said, usable in ((" ".join(conv.FFMPEG_NEEDS.values()), True), ("Unknown filter 'ass'.", False)):
            with tempfile.TemporaryDirectory() as t, mock.patch.object(conv, "BASE", Path(t)), mock.patch.object(conv.shutil, "which", lambda name: "x.exe"), \
                    mock.patch.object(conv.subprocess, "run", return_value=mock.Mock(stdout=said.encode())):
                conv.find_tool.cache_clear()
                self.addCleanup(conv.find_tool.cache_clear)
                if usable:
                    self.assertEqual(conv.find_tool("ffmpeg"), "x.exe")
                else:
                    with self.assertLogs(conv.log, "WARNING"):
                        self.assertIsNone(conv.find_tool("ffmpeg"))
                    self.assertEqual(conv.find_tool("fluidsynth"), "x.exe")

    def test_still_text_is_drawn_only_when_it_changes(self):
        lines = [[conv.Syllable(5 + 3 * i + k * 0.5, f"la{k} ", 5.4 + 3 * i + k * 0.5) for k in range(5)] for i in range(4)]
        still, sung, changes = conv.build_ass(conv.Song(20, lines), "Artist", "Title")
        self.assertEqual((still.count(",Current,,"), sung.count(",Sung,,"), sung.count(",Next,,")), (4, 4, 0))
        self.assertLess(len(changes), 20 * conv.FPS / 2)

        def chosen(expression):
            return {n for a, b in re.findall(r"between\(n,(\d+),(\d+)\)", expression) for n in range(int(a), int(b) + 1)}

        # A segment starts and ends with a frame of its own: without the last one ffmpeg never stops.
        self.assertEqual(chosen(conv._select({5, 100, 101, 300}, 100, 50)), {0, 1, 49})
        self.assertEqual(chosen(conv._select(set(), 0, 1)), {0})
        many = set(range(0, 9000, 3))
        short = conv._select(many, 0, 9000, most=50)
        self.assertLessEqual(short.count("between"), 50)
        self.assertLessEqual(many, chosen(short))
        depth = max(sum((c == "(") - (c == ")") for c in short[:i]) for i in range(len(short)))
        self.assertLess(depth, 10)               # ffmpeg refuses expressions that are nested too much

    def test_split_notes_plays_each_note_once(self):
        def track(channel, controller=b""):
            return controller + b"".join(bytes([0, 0x90 | channel, 40 + i % 30, 90, 10, 0x80 | channel, 40 + i % 30, 0]) for i in range(300))

        def notes(data):
            return [(channel, tick, data[position - 1]) for channel, tick, position in conv._read_events(data)[4]]

        body = track(0) + track(1, bytes([0, 0xB1, 126, 0])) + track(9) + b"\0\xff\x2f\0"
        data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(body)) + body
        parts = [notes(part) for part in conv.split_notes(data, 4)]
        self.assertEqual(sorted(n for part in parts for n in part), sorted(notes(data)))
        self.assertEqual([sum(any(n[0] == channel for n in part) for part in parts) for channel in (0, 1, 9)], [4, 1, 1])
        self.assertEqual(conv.split_notes(data, 1), [data])

    def test_cancel_stops_a_running_tool(self):
        job = conv.Job()
        threading.Timer(0.5, job.cancel).start()
        started = time.monotonic()
        with self.assertRaises(conv.Cancelled):
            job.run([sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertLess(time.monotonic() - started, 10)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_tools_are_not_slowed_down_to_save_energy(self):
        process = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, creationflags=conv.PROCESS_FLAGS)
        try:
            conv.keep_speed(process)
            state = (ctypes.c_ulong * 3)(1, 0, 9)
            get_information = ctypes.windll.kernel32.GetProcessInformation
            get_information.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
            if not get_information(int(process._handle), 4, state, 12):
                self.skipTest("this Windows cannot tell")
            self.assertEqual(list(state), [1, 1, 0])
        finally:
            process.communicate(b"\n")

    def test_automatic_encoder_prefers_the_hardware(self):
        def chosen(wanted, *available):
            return conv.choose_encoder(wanted, lambda name: name in available)

        self.assertEqual(chosen("auto", "nvenc", "quicksync"), "nvenc")
        self.assertEqual(chosen("auto", "quicksync"), "quicksync")
        self.assertEqual(chosen("auto"), "cpu")
        self.assertEqual(chosen("cpu", "nvenc", "quicksync"), "cpu")
        with self.assertLogs(conv.log, "WARNING"):       # what the user chose is not replaced by other hardware
            self.assertEqual(chosen("nvenc", "quicksync"), "cpu")

    def test_timings_tell_when_each_tool_ran(self):
        job = conv.Job()
        job.run([sys.executable, "-c", "import time; time.sleep(0.3)", "v0.mp4"])
        with self.assertRaises(RuntimeError):
            job.run([sys.executable, "-c", "raise SystemExit(1)", "broken.wav"])
        (what, start, end), = job.steps          # a tool that failed is not a step
        self.assertTrue(what.endswith(" v0.mp4"))
        self.assertGreaterEqual(end - start, 0.3)
        job.steps = [("second", 2, 3.04), ("first", 0, 2.5)]
        self.assertEqual(job.timings(), "first 0.0-2.5, second 2.0-3.0")


class VideoFileTest(unittest.TestCase):
    """convert() with the real steps around the rendering, which is replaced."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "Song.mid"
        self.source.write_bytes(midi(WORDS))

        def run(job, cmd):                                            # only the last step: it writes the finished video
            tags = " ".join(str(x) for x in cmd).encode()
            Path(cmd[-1]).write_bytes(box(b"ftyp", b"isom") + box(b"moov", tags) + box(b"mdat", b"x"))

        for target, name, value in ((conv, "_render_background", lambda job: None), (conv, "_render_audio", lambda *a: None),
                                    (conv, "_render_video", lambda *a: 1), (conv.Job, "run", run), (conv, "REPLACE_TIMEOUT", 0.6)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def convert(self):
        output = conv.find_video(self.source, self.folder)
        conv.convert(self.source, output, None, 1)
        return output

    def test_a_song_dated_in_the_future_becomes_ready(self):
        future = time.time() + 10 * 365 * 86400
        os.utime(self.source, (future, future))
        self.assertTrue(conv.is_ready(self.source, self.convert()))

    def test_a_video_in_use_is_replaced_later_or_explained(self):
        output = self.convert()
        f = open(output, "rb")
        self.addCleanup(f.close)
        if os.name == "nt":
            with self.assertRaisesRegex(RuntimeError, "in use"):
                self.convert()
            self.assertTrue(output.exists())
            self.assertEqual(list(self.folder.glob("*.partial.mp4")), [])
        threading.Timer(0.3, f.close).start()
        self.convert()

    def test_a_video_follows_its_song_when_a_twin_arrives(self):
        old, twin = self.convert(), self.source.with_suffix(".kar")
        self.assertEqual(old.name, "Song.mp4")
        twin.write_bytes(midi(WORDS))
        self.assertFalse(conv.find_video(twin, self.folder).exists())      # it is not the video of this one
        self.assertTrue(old.exists())
        new = conv.find_video(self.source, self.folder)
        self.assertEqual((new.name, new.exists(), old.exists()), ("Song (mid).mp4", True, False))
        self.assertTrue(conv.is_ready(self.source, new))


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

        def fake_convert(source, output, sf2, cpus, encoder, job, guide, artist):
            self.guide, self.artist = guide, artist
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

    def start_slow(self, title, deck=False):
        """Start a conversion that lasts until it is stopped. Return the song's id and, for a deck, its open connection."""
        song = self.service.songs[self.id(title)]
        self.slow.add(song.source.stem)
        if not deck:
            self.service.request(song.id)
        else:
            path = "/" + self.call("GET", "/api/vdj/stream/" + song.id)[1].decode().split("/", 3)[3]
            self.assertTrue(path.startswith("/live/"))
            deck = socket.create_connection(self.http.server_address)
            self.addCleanup(deck.close)
            deck.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
            deck.recv(100)
        self.wait_until(lambda: song.source.stem in self.order)
        return song.id, deck

    def wait_until(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_a_ready_video_plays_while_it_waits_to_be_rebuilt(self):
        ready = self.id("Innuendo")
        self.call("GET", "/api/vdj/stream/" + ready)
        self.start_slow("Waterloo")
        self.service.request(ready, force=True)
        self.assertIn(b"/media/", self.call("GET", "/api/vdj/stream/" + ready)[1])
        self.assertIn(ready, self.service._queue)                 # still to be rebuilt

    def test_an_abandoned_song_gives_way(self):
        abandoned, deck = self.start_slow("Waterloo", deck=True)
        self.slow.add("Queen - Innuendo")
        wanted = self.id("Innuendo")
        self.assertIn(b"/live/", self.call("GET", "/api/vdj/stream/" + wanted)[1])
        self.assertEqual(self.service._current, abandoned)        # a deck is still waiting for it
        deck.close()
        self.wait_until(lambda: self.service._current == wanted)
        self.assertEqual(self.service._queue, [abandoned])
        self.assertEqual(self.service._urgent, {wanted})

    def test_a_song_wanted_by_two_decks_keeps_its_place(self):
        song_id, first = self.start_slow("Waterloo", deck=True)
        second = self.start_slow("Waterloo", deck=True)[1]
        self.wait_until(lambda: self.service._watched[song_id] == 2)
        first.close()
        self.wait_until(lambda: self.service._watched[song_id] == 1)
        self.assertIn(song_id, self.service._urgent)
        second.close()
        self.wait_until(lambda: song_id not in self.service._urgent)
        self.assertEqual(self.service._current, song_id)          # nobody else is waiting: it goes on

    def test_two_decks_pause_the_batch_once(self):
        paused = self.start_slow("Waterloo")[0]
        with self.service._changed:                               # both before the batch has stopped
            self.service.request(self.id("Innuendo"), urgent=True)
            self.service.request(self.id("Città vuota"), urgent=True)
            self.assertEqual(self.service._queue, [self.id("Innuendo"), self.id("Città vuota"), paused])

    def test_convert_right_after_stop(self):
        song_id = self.start_slow("Waterloo")[0]
        with self.service._changed:                               # the conversion has no time to stop in between
            self.service.cancel(song_id)
            self.slow.clear()
            self.service.request(song_id)
        self.assertTrue(self.service.wait(song_id, 10))
        self.assertEqual(self.service.describe(self.service.songs[song_id])["state"], "ready")

    def test_rebuild_during_a_conversion(self):
        song_id = self.start_slow("Waterloo")[0]
        self.service.request(song_id, force=True)
        self.assertEqual(self.service._queue, [])                 # the one in progress gives the same result
        self.service.update_settings({"guide": "off"})
        self.service.request(song_id, force=True)
        self.assertEqual(self.service._queue, [song_id])

    def test_the_folder_can_give_the_artist(self):
        folder = self.library / "Italian" / "Lucio-Battisti"
        folder.mkdir()
        for f in (folder / "Il-mio-canto-libero.mid", folder / "Mogol - Emozioni.mid", self.library / "Loose.mid"):
            f.write_bytes(midi(WORDS))
        self.call("POST", "/api/rescan")
        song_id = self.id("Il mio canto libero")
        artist = lambda title: self.service.songs[self.id(title)].artist
        self.assertEqual(artist("Il mio canto libero"), "")
        self.assertEqual(self.call("POST", "/api/settings", {"artist": "other"})[0].status, 400)
        self.assertEqual(self.call("POST", "/api/settings", {"artist": "folder"})[0].status, 200)
        self.assertEqual([artist(t) for t in ("Il mio canto libero", "Emozioni", "Loose")], ["Lucio Battisti", "Mogol", ""])
        self.assertEqual(self.id("Il mio canto libero"), song_id)
        for words in ("lucio battisti", "lucio-battisti", "mio canto", "mio-canto"):
            self.assertIn(song_id, [s.id for s in self.service.find(words)], words)
        self.call("GET", "/api/vdj/stream/" + song_id)
        self.assertEqual(self.artist, "Lucio Battisti")               # for the title screen

    def test_bad_file_names_are_skipped(self):
        try:
            (self.library / "Bad\ud83d.mid").write_bytes(midi(WORDS))
        except (OSError, UnicodeError):
            self.skipTest("this system does not allow such names")
        self.addCleanup(os.remove, self.library / "Bad\ud83d.mid")
        with self.assertLogs(server.log, "WARNING") as logs:
            self.assertEqual(self.call("POST", "/api/rescan")[0].status, 200)
        self.assertIn("skipped 1 file", logs.output[0])
        self.assertEqual(len(self.service.songs), 3)

    def test_one_reader_at_a_time_and_nothing_is_read_twice(self):
        with self.service._read_lock:
            pass                                                  # the first scan has been read
        for i in range(30):
            (self.library / f"New {i:02}.mid").write_bytes(midi(WORDS))
        real, read, active, most = conv.read_song, [], [], []

        def slow(source):
            active.append(1)
            most.append(len(active))
            time.sleep(0.02)
            read.append(source.name)
            active.pop()
            return real(source)

        with mock.patch.object(conv, "read_song", slow):
            for _ in range(4):
                self.service.scan()
                time.sleep(0.1)
            self.wait_until(lambda: all(s.known for s in self.service.songs.values()))
        self.assertEqual((max(most), len(read)), (1, 30))

    def test_the_index_is_kept_when_the_service_stops(self):
        with self.service._read_lock:
            pass
        for i in range(40):
            (self.library / f"New {i:02}.mid").write_bytes(midi(WORDS))
        real = conv.read_song
        with mock.patch.object(conv, "read_song", lambda source: (time.sleep(0.02), real(source))[1]):
            self.service.scan()
            time.sleep(0.2)
            self.service.stop()
        self.assertTrue(3 < len(self.service._load("index.json")) < 43)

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

    def test_a_missing_drive_does_not_block_the_other_settings(self):
        missing = str(self.library / "unplugged")
        self.service.settings.update(library=missing, soundfont=missing + ".sf2")
        everything = {**self.service.settings, "cpus": 1}         # the page always sends all of them
        self.assertEqual(self.call("POST", "/api/settings", everything)[0].status, 200)
        self.assertEqual(self.service.settings["cpus"], 1)
        self.assertEqual(self.call("POST", "/api/settings", {"library": missing + "2"})[0].status, 400)

    def test_reading_a_video_does_not_keep_it_open(self):
        song = self.service.songs[self.id("Waterloo")]
        song.output.parent.mkdir(parents=True, exist_ok=True)
        song.output.write_bytes(bytes(30_000_000))
        player = socket.create_connection(self.http.server_address)      # it reads a little, then pauses
        self.addCleanup(player.close)
        player.sendall(f"GET /media/{song.id}/x.mp4 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        player.recv(100)
        new = song.output.with_suffix(".new")
        new.write_bytes(b"new")
        os.replace(new, song.output)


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

    def test_stopping_leaves_no_partial_download(self):
        with tempfile.TemporaryDirectory() as t:
            base, begun = Path(t), threading.Event()
            (base / ".ffmpeg-old").mkdir()
            (base / ".ffmpeg-old" / "download.zip").write_bytes(b"x")      # from a computer that was switched off

            class Endless:
                headers = {}
                __enter__ = lambda self: self
                __exit__ = lambda self, *a: None

                def read(self, size):
                    begun.set()
                    time.sleep(0.01)
                    return bytes(size)

            real, clean = get_tools.download, get_tools.clean
            service = server.Service(base / "data")
            with mock.patch.object(get_tools.urllib.request, "urlopen", lambda *a, **k: Endless()), \
                    mock.patch.object(get_tools, "download", lambda name, **k: real(name, base=base, **k)), \
                    mock.patch.object(get_tools, "clean", lambda: clean(base)), mock.patch.object(conv, "find_tool", lambda name: None), \
                    mock.patch.object(conv, "encoder_works", lambda name: False), mock.patch.object(conv, "limit_cpus", lambda n: [0]), \
                    mock.patch.object(server.os, "name", "nt"), self.assertLogs(server.log, "ERROR"):
                service.start()
                self.assertTrue(begun.wait(10))
                service.stop()
                self.assertEqual([p.name for p in base.iterdir()], ["data"])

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
