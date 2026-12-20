"""Local service behind the VirtualDJ plugin and the control panel.

Usage:  python server.py [--open]

Listens on 127.0.0.1 only. It indexes the MIDI library, converts songs on demand
and serves the finished videos to VirtualDJ.
"""
import argparse
import collections
import hashlib
import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.request
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import convert as conv

VERSION = "0.1.0"
HOST, PORT = "127.0.0.1", 8766
DECK_WAIT = 55                # seconds a deck waits for a conversion; the plugin gives up after 65
RESCAN_AFTER = 60             # seconds before browsing from VirtualDJ triggers a new scan
WEB = conv.BASE / "web"
log = logging.getLogger("vdj-karaoke")


def _plain(text):
    """Lower case without accents, for searching."""
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).casefold()


def _short_hash(text):
    return hashlib.sha1(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest()[:16]


@dataclass
class Song:
    id: str
    source: Path
    output: Path
    folder: str               # relative to the library, "" for the top folder
    artist: str
    title: str
    search: str
    duration: float = 0.0
    lyrics: bool = True
    error: str = ""


class Service:
    def __init__(self, data):
        self.data = Path(data)
        self.data.mkdir(parents=True, exist_ok=True)
        self.settings = {"library": "", "videos": str(conv.BASE / "Karaoke Videos"), "soundfont": "", "encoder": "auto",
                         "cpus": min(4, os.cpu_count() or 4)}
        self.settings.update({k: v for k, v in self._load("settings.json").items() if k in self.settings})
        self.songs = {}
        self.revision = 0                 # grows whenever the song list or a song's state changes
        self.scanned_at = 0.0
        self.messages = collections.deque(maxlen=200)
        self.encoders = {"cpu": True}     # filled in by the probe; a missing key means "not known yet"
        self._probed = threading.Event()
        self._scan_lock = threading.Lock()
        # Queue state, guarded by _changed.
        self._changed = threading.Condition()
        self._queue = []                  # song ids; urgent ones always come first
        self._urgent = set()
        self._force = set()
        self._current = None
        self._job = None
        self._started = 0.0
        self.failed = {}
        self._stopping = False
        self._threads = []

    # ---------------------------------------------------------------- settings

    def _load(self, name):
        try:
            value = json.loads((self.data / name).read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, name, value):
        partial = self.data / (name + ".partial")
        partial.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(partial, self.data / name)

    def soundfont(self):
        chosen = self.settings["soundfont"]
        return Path(chosen) if chosen else conv.find_soundfont()

    def update_settings(self, new):
        merged = dict(self.settings)
        for key in ("library", "videos", "soundfont"):
            if key in new:
                merged[key] = str(new[key]).strip().strip('"')
        if merged["library"] and not Path(merged["library"]).is_dir():
            raise ValueError("The song folder does not exist.")
        if not merged["videos"] or not Path(merged["videos"]).is_absolute():
            raise ValueError("Enter the full path of the video folder.")
        if merged["soundfont"] and not (Path(merged["soundfont"]).is_file() and Path(merged["soundfont"]).suffix.lower() in (".sf2", ".sf3")):
            raise ValueError("The SoundFont must be an existing .sf2 or .sf3 file.")
        if "encoder" in new:
            if new["encoder"] not in ("auto", *conv.ENCODERS):
                raise ValueError("Unknown video encoder.")
            merged["encoder"] = new["encoder"]
        if "cpus" in new:
            try:
                merged["cpus"] = max(1, min(int(new["cpus"]), os.cpu_count() or 1))
            except (TypeError, ValueError):
                raise ValueError("The CPU limit must be a number.") from None
        rescan = any(merged[k] != self.settings[k] for k in ("library", "videos"))
        self.settings = merged
        self._save("settings.json", merged)
        if rescan:
            self.scan()

    def problems(self):
        found = []
        if not self.settings["library"]:
            found.append("Choose the folder that contains your MIDI/KAR files.")
        elif not Path(self.settings["library"]).is_dir():
            found.append("The song folder is not available.")
        sf2 = self.soundfont()
        if not sf2 or not sf2.is_file():
            found.append("Choose a General MIDI SoundFont (.sf2).")
        found += [f"{name} is missing." for tool, name in (("ffmpeg", "ffmpeg"), ("fluidsynth", "FluidSynth")) if not conv.find_tool(tool)]
        return found

    # ---------------------------------------------------------------- library

    def scan(self):
        with self._scan_lock:
            songs = {}
            library = self.settings["library"]
            if library and Path(library).is_dir():
                root, videos = Path(library), Path(self.settings["videos"])
                files = (Path(folder) / name for folder, _, names in os.walk(root) for name in names)
                for f in sorted(x for x in files if x.suffix.lower() in conv.MIDI_TYPES):
                    relative = f.relative_to(root)
                    parent = relative.parent.as_posix()
                    folder = unicodedata.normalize("NFC", "" if parent == "." else parent)
                    artist, title = conv.split_name(f)
                    song = Song(_short_hash(relative.as_posix()), f, videos / relative.parent / conv.video_name(f), folder, artist, title,
                                _plain(f"{artist} {title} {folder}"))
                    known = self.songs.get(song.id)
                    if known:
                        song.duration, song.lyrics, song.error = known.duration, known.lyrics, known.error
                    songs[song.id] = song
            self.songs = songs
            self.scanned_at = time.monotonic()
            self.revision += 1
        log.info("library: %d songs", len(songs))
        self._spawn(self._read_details)

    def _read_details(self):
        """Read length and lyrics of every song in the background, reusing what is already known."""
        cache, changed = self._load("index.json"), False
        for song in list(self.songs.values()):
            if self._stopping:
                return
            try:
                stat = song.source.stat()
                stamp = [stat.st_mtime_ns, stat.st_size]
                entry = cache.get(song.id)
                if not entry or entry["stamp"] != stamp:
                    parsed = conv.read_song(song.source)
                    entry = cache[song.id] = {"stamp": stamp, "duration": round(parsed.duration, 1), "lyrics": bool(parsed.lines), "error": ""}
                    changed = True
                    time.sleep(0.005)     # stay out of the way while music is playing
            except Exception as e:
                entry = cache[song.id] = {"stamp": [0, 0], "duration": 0, "lyrics": False, "error": f"Unreadable file: {e}"}
                changed = True
            song.duration, song.lyrics, song.error = entry["duration"], entry["lyrics"], entry["error"]
        if changed:
            self._save("index.json", cache)
        self.revision += 1

    def find(self, query="", folder="all"):
        words = _plain(query).split()
        result = [s for s in list(self.songs.values()) if all(w in s.search for w in words)]
        if folder == "ready":
            result = [s for s in result if conv.is_ready(s.source, s.output)]
        elif folder != "all":
            result = [s for s in result if _short_hash(s.folder) == folder]
        return sorted(result, key=lambda s: (_plain(s.artist), _plain(s.title)))

    def folders(self):
        names = sorted({s.folder for s in list(self.songs.values()) if s.folder}, key=_plain)
        return [("all", "All songs"), ("ready", "Ready to play")] + [(_short_hash(n), n) for n in names]

    # ---------------------------------------------------------------- queue

    def request(self, song_id, urgent=False, force=False):
        """Queue a conversion. An urgent one (a deck is waiting) goes ahead of everything else."""
        song = self.songs[song_id]
        with self._changed:
            if conv.is_ready(song.source, song.output) and not force:
                return
            self.failed.pop(song_id, None)
            if force:
                self._force.add(song_id)
            if urgent:
                self._urgent.add(song_id)
            if self._current != song_id:
                if song_id in self._queue:
                    if not urgent:
                        return
                    self._queue.remove(song_id)
                if urgent:
                    self._queue.insert(sum(i in self._urgent for i in self._queue), song_id)
                    if self._current and self._current not in self._urgent:
                        # Pause the batch: its song starts again once the deck has been served.
                        self._queue.insert(sum(i in self._urgent for i in self._queue), self._current)
                        self._job.cancel()
                else:
                    self._queue.append(song_id)
            self.revision += 1
            self._changed.notify_all()

    def wait(self, song_id, timeout):
        """Wait for a requested conversion. Return False if it is still going on."""
        with self._changed:
            return self._changed.wait_for(lambda: self._current != song_id and song_id not in self._queue, timeout)

    def cancel(self, song_id=None):
        with self._changed:
            doomed = [song_id] if song_id else list(self._queue) + [self._current]
            self._queue = [i for i in self._queue if i not in doomed]
            self._urgent.difference_update(doomed)
            self._force.difference_update(doomed)
            if self._current and self._current in doomed:
                self._job.cancel()
            self.revision += 1
            self._changed.notify_all()

    def _work(self):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._queue or self._stopping)
                if self._stopping:
                    return
                song_id = self._queue.pop(0)
                song = self.songs.get(song_id)
                if not song or (conv.is_ready(song.source, song.output) and song_id not in self._force):
                    self._urgent.discard(song_id)
                    self.revision += 1
                    self._changed.notify_all()
                    continue
                self._current, self._job, self._started = song_id, conv.Job(), time.monotonic()
                self.revision += 1
            error = None
            try:
                problems = self.problems()
                if problems:
                    raise RuntimeError(problems[0])
                settings = dict(self.settings)
                cpus = conv.limit_cpus(settings["cpus"])
                encoder = conv.choose_encoder(settings["encoder"], self._encoder_works)
                conv.convert(song.source, song.output, self.soundfont(), len(cpus), encoder, self._job)
                log.info("converted %s in %.0f s (%s)", song.source.stem, time.monotonic() - self._started, encoder)
            except conv.Cancelled:
                log.info("stopped %s", song.source.stem)
            except Exception as e:
                error = str(e)
                log.error("could not convert %s: %s", song.source.stem, e)
            with self._changed:
                if song_id not in self._queue:       # a paused song keeps its flags
                    self._urgent.discard(song_id)
                    self._force.discard(song_id)
                if error:
                    self.failed[song_id] = error
                self._current = self._job = None
                self.revision += 1
                self._changed.notify_all()

    def _probe_encoders(self):
        for name in conv.ENCODERS:
            if name != "cpu":
                self.encoders[name] = conv.encoder_works(name)
        self._probed.set()
        self.revision += 1

    def _encoder_works(self, name):
        self._probed.wait(30)
        return self.encoders.get(name, False)

    # ---------------------------------------------------------------- lifecycle and views

    def _spawn(self, target):
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread

    def start(self):
        conv.limit_cpus(self.settings["cpus"])
        self._threads = [self._spawn(self._work), self._spawn(self._probe_encoders), self._spawn(self.scan)]

    def stop(self):
        with self._changed:
            self._stopping = True
            if self._job:
                self._job.cancel()
            self._changed.notify_all()
        if self._threads:
            self._threads[0].join(10)

    def describe(self, song):
        if song.id == self._current:
            state = "converting"
        elif song.id in self._queue:
            state = "queued"
        elif song.id in self.failed:
            state = "failed"
        else:
            state = "ready" if conv.is_ready(song.source, song.output) else "new"
        return {"id": song.id, "artist": song.artist, "title": song.title, "folder": song.folder, "duration": song.duration,
                "lyrics": song.lyrics, "state": state, "error": self.failed.get(song.id) or song.error}

    def state(self):
        with self._changed:
            queue, current, started = list(self._queue), self._current, self._started
        sf2 = self.soundfont()
        return {"version": VERSION, "revision": self.revision, "settings": self.settings, "soundfont": sf2.name if sf2 else "",
                "problems": self.problems(), "encoders": self.encoders, "cpuCount": os.cpu_count() or 1,
                "songs": len(self.songs), "folders": self.folders(),
                "current": self.describe(self.songs[current]) | {"seconds": round(time.monotonic() - started)} if current in self.songs else None,
                "queue": [self.describe(self.songs[i]) for i in queue[:50] if i in self.songs], "queued": len(queue),
                "log": list(self.messages)[-60:]}


# ---------------------------------------------------------------- HTTP

class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def make_handler(service, shutdown=lambda: None):
    def song(song_id):
        if song_id not in service.songs:
            raise HttpError(404, "Unknown song. Refresh the list.")
        return service.songs[song_id]

    def tsv(rows):
        return "\n".join("\t".join(re.sub(r"[\t\r\n]+", " ", str(c)) for c in row) for row in rows)

    def comment(s):
        status = "Ready" if conv.is_ready(s.source, s.output) else "Not converted"
        return s.error or (status if s.lyrics else f"{status}, no lyrics")

    def tracks(songs):
        # id, title, artist, seconds, comment, is video, is karaoke
        return tsv((s.id, s.title, s.artist, round(s.duration), comment(s), 1, 1) for s in songs)

    def media_url(s):
        return f"http://{HOST}:{PORT}/media/{s.id}/{quote(s.output.name)}"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def log_message(self, *args):
            pass

        def _allowed(self, post=False):
            # Only this computer, and no other web site open in the user's browser.
            if (self.headers.get("Host") or "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
                raise HttpError(403, "Local access only.")
            if self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
                raise HttpError(403, "Local access only.")
            if post and self.headers.get("X-VDJ-Karaoke") != "1":
                raise HttpError(403, "Use the control panel or the plugin.")

        def _send(self, body, kind="text/plain; charset=utf-8", status=200):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _json(self, value):
            self._send(json.dumps(value, ensure_ascii=False), "application/json; charset=utf-8")

        def _media(self, s):
            try:
                f = open(s.output, "rb")
            except OSError:
                raise HttpError(404, "This video is not ready.") from None
            with f:
                size = os.fstat(f.fileno()).st_size
                first, last, status = 0, size - 1, 200
                wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
                if wanted and any(wanted.groups()):
                    a, b = wanted.groups()
                    first = int(a) if a else max(0, size - int(b))
                    last = min(int(b), size - 1) if a and b else size - 1
                    status = 206
                    if first > last:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                self.send_response(status)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(last - first + 1))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
                self.end_headers()
                if self.command == "HEAD":
                    return
                f.seek(first)
                left = last - first + 1
                while left > 0:
                    block = f.read(min(left, 256 * 1024))
                    if not block:
                        break
                    self.wfile.write(block)
                    left -= len(block)

        def _handle(self, action):
            try:
                action()
            except HttpError as e:
                self._send(str(e), status=e.status)
            except (ConnectionError, TimeoutError):
                self.close_connection = True      # the player closed the stream: normal
            except Exception:
                log.exception("request failed: %s", self.path)
                self.close_connection = True
                try:
                    self._send("Internal error. See the log.", status=500)
                except OSError:
                    pass

        def do_GET(self):
            self._handle(self._get)

        do_HEAD = do_GET

        def do_POST(self):
            self._handle(self._post)

        def _get(self):
            self._allowed()
            url = urlsplit(self.path)
            parts = [unquote(p) for p in url.path.strip("/").split("/")]
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            match parts:
                case [""]:
                    self._send((WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
                case ["api", "state"]:
                    self._json(service.state())
                case ["api", "songs"]:
                    found = service.find(query.get("q", ""), query.get("folder", "all"))
                    self._json({"total": len(found), "songs": [service.describe(s) for s in found[:300]]})
                # Plain text for the plugin, one item per line, fields separated by tabs.
                case ["api", "vdj", "folders"]:
                    if time.monotonic() - service.scanned_at > RESCAN_AFTER:
                        service._spawn(service.scan)
                    self._send(tsv(service.folders()))
                case ["api", "vdj", "folder", folder]:
                    self._send(tracks(service.find(folder=folder)))
                case ["api", "vdj", "search"]:
                    self._send(tracks(service.find(query.get("q", ""))[:200]))
                case ["api", "vdj", "stream", song_id]:
                    s = song(song_id)
                    service.request(s.id, urgent=True)
                    if not service.wait(s.id, DECK_WAIT):
                        raise HttpError(409, "Still converting. Load the song again in a moment.")
                    if not conv.is_ready(s.source, s.output):
                        raise HttpError(502, service.failed.get(s.id, "The conversion was stopped."))
                    self._send(media_url(s))
                case ["media", song_id, _]:
                    self._media(song(song_id))
                case _:
                    raise HttpError(404, "Not found.")

        def _post(self):
            size = int(self.headers.get("Content-Length") or 0)
            if size > 1_000_000:
                self.close_connection = True
                raise HttpError(413, "Request too large.")
            raw = self.rfile.read(size)
            self._allowed(post=True)
            try:
                body = json.loads(raw) if raw else {}
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                raise HttpError(400, "Invalid request.") from None
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            match [unquote(p) for p in url.path.strip("/").split("/")]:
                case ["api", "settings"]:
                    try:
                        service.update_settings(body)
                    except ValueError as e:
                        raise HttpError(400, str(e)) from None
                case ["api", "prepare", song_id]:
                    service.request(song(song_id).id, force=bool(body.get("force")))
                case ["api", "prepare"]:
                    folder = query.get("folder") or str(body.get("folder", "all"))
                    for s in service.find(str(body.get("q", "")), folder):
                        service.request(s.id, force=bool(body.get("force")))
                case ["api", "cancel", song_id]:
                    service.cancel(song(song_id).id)
                case ["api", "cancel"]:
                    service.cancel()
                case ["api", "rescan"]:
                    service.scan()
                case ["api", "shutdown"]:
                    self.close_connection = True
                    self._json({"ok": True})
                    shutdown()
                    return
                case _:
                    raise HttpError(404, "Not found.")
            self._json({"ok": True})

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"     # on Windows it would let two copies share the port


class _Memory(logging.Handler):
    def __init__(self, messages):
        super().__init__()
        self.messages = messages

    def emit(self, record):
        self.messages.append({"time": time.strftime("%H:%M:%S", time.localtime(record.created)), "level": record.levelname.lower(),
                              "text": record.getMessage()})


def main():
    p = argparse.ArgumentParser(description="Local service for karaoke videos in VirtualDJ.")
    p.add_argument("--open", action="store_true", help="open the control panel in the browser")
    args = p.parse_args()
    panel = f"http://{HOST}:{PORT}/"
    service = Service(conv.BASE / "data")
    try:
        server = Server((HOST, PORT), make_handler(service, lambda: threading.Thread(target=server.shutdown).start()))
    except OSError:
        try:
            with urllib.request.urlopen(panel + "api/state", timeout=3) as r:
                running = "encoders" in json.load(r)
        except (OSError, ValueError):
            running = False
        if not running:
            sys.exit(f"Port {PORT} is used by another program.")
        print(f"Already running: {panel}")
        if args.open:
            webbrowser.open(panel)
        return
    log.setLevel(logging.INFO)
    file_log = logging.handlers.RotatingFileHandler(service.data / "server.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    for handler in (file_log, _Memory(service.messages)):
        log.addHandler(handler)
    service.start()
    print(f"VDJ Karaoke {VERSION} is running: {panel}\nKeep this window open while you use VirtualDJ. Press Ctrl+C to stop.", flush=True)
    if args.open:
        webbrowser.open(panel)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
        server.server_close()


if __name__ == "__main__":
    main()
