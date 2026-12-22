"""Local service behind the VirtualDJ plugin and the control panel.

Usage:  python server.py [--open]         in this window
        python server.py --background     without a window, as start.bat does
        python server.py --stop           as stop.bat does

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
import socket
import subprocess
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
import get_tools
import live

VERSION = "1.1.0"
HOST, PORT = "127.0.0.1", 8766
PANEL = f"http://{HOST}:{PORT}/"
USUAL_LENGTH = 210               # seconds, for a song that has not been read yet
START_WAIT = 20               # seconds allowed to start or stop the service
DECK_WAIT = 55                # seconds a deck waits for a conversion; the plugin gives up after 65
STOP_WAIT = 12                # seconds for the work in progress to stop in an orderly way
RESCAN_AFTER = 60             # seconds before browsing from VirtualDJ triggers a new scan
WEB = conv.BASE / "web"
PLUGIN = conv.BASE / "plugin" / "build" / "VDJ Karaoke.dll"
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
    known: bool = False                  # have the length and the lyrics been read?
    error: str = ""


class Service:
    def __init__(self, data):
        self.data = Path(data)
        self.data.mkdir(parents=True, exist_ok=True)
        self.settings = {"library": "", "videos": str(conv.BASE / "Karaoke Videos"), "soundfont": "", "encoder": "auto", "guide": "low", "artist": "file",
                         "cpus": min(4, os.cpu_count() or 4)}
        self.settings.update({k: v for k, v in self._load("settings.json").items() if k in self.settings})
        self.songs = {}
        self.revision = 0                 # grows whenever the song list or a song's state changes
        self.scanned_at = 0.0
        self.messages = collections.deque(maxlen=200)
        self.encoders = {"cpu": True}     # filled in by the probe; a missing key means "not known yet"
        self._probed = threading.Event()
        self._downloads = {}              # what to say about each missing tool
        self._scan_lock = threading.Lock()
        self._scans = 0
        self._read_lock = threading.Lock()
        self._browse_lock = threading.Lock()
        self._ours = {}                   # video path: (time and size, made by this program), to read each file once
        self._dialog = None               # the process that shows the "Browse" window
        # Queue state, guarded by _changed.
        self._changed = threading.Condition()
        self._queue = []                  # song ids; urgent ones always come first
        self._urgent = set()
        self._force = set()
        self._watched = collections.Counter()      # decks that are receiving each song
        self._current = None
        self._job = None
        self._using = {}                  # the settings of the current conversion
        self._started = 0.0
        self._pace = 0.07                 # seconds of conversion for each second of music, from the last one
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
        # A path that stays the same may be on a drive that is not connected now.
        changed = {k for k in ("library", "videos", "soundfont") if merged[k] != self.settings[k]}
        if "library" in changed and merged["library"] and not Path(merged["library"]).is_dir():
            raise ValueError("The song folder does not exist.")
        if "videos" in changed and not (merged["videos"] and Path(merged["videos"]).is_absolute()):
            raise ValueError("Enter the full path of the video folder.")
        if "soundfont" in changed and merged["soundfont"] and not (Path(merged["soundfont"]).is_file() and Path(merged["soundfont"]).suffix.lower() in (".sf2", ".sf3")):
            raise ValueError("The SoundFont must be an existing .sf2 or .sf3 file.")
        if "encoder" in new:
            if new["encoder"] not in ("auto", *conv.ENCODERS):
                raise ValueError("Unknown video encoder.")
            merged["encoder"] = new["encoder"]
        if "guide" in new:
            if new["guide"] not in conv.GUIDE:
                raise ValueError("Unknown level of the guide melody.")
            merged["guide"] = new["guide"]
        if "artist" in new:
            if new["artist"] not in ("file", "folder"):
                raise ValueError("The artist comes from the file name or from the folder.")
            merged["artist"] = new["artist"]
        if "cpus" in new:
            try:
                merged["cpus"] = max(1, min(int(new["cpus"]), os.cpu_count() or 1))
            except (TypeError, ValueError):
                raise ValueError("The CPU limit must be a number.") from None
        rescan = changed & {"library", "videos"} or merged["artist"] != self.settings["artist"]
        self.settings = merged
        self._save("settings.json", merged)
        if rescan:
            self.scan()

    def browse(self, kind, current=""):
        """Let the user choose a path in a window of the operating system. Return "" if they close it."""
        if not self._browse_lock.acquire(blocking=False):
            raise RuntimeError("The selection window is already open. It may be behind the browser.")
        try:
            self._dialog = subprocess.Popen([sys.executable, str(conv.BASE / "browse.py"), kind, current], stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            chosen, errors = self._dialog.communicate()
            if self._dialog.returncode and not self._stopping:
                log.error("selection window: %s", errors.decode("utf-8", "replace").strip()[-300:])
                raise RuntimeError("The selection window could not be opened. Type the path instead.")
            return chosen.decode("utf-8")
        finally:
            self._dialog = None
            self._browse_lock.release()

    def path_problems(self):
        """What is wrong with each path in the settings, by setting name."""
        found = {}
        library, videos, sf2 = self.settings["library"], self.settings["videos"], self.soundfont()
        if not library:
            found["library"] = "The song folder is not set. Choose the folder that contains your MIDI/KAR files."
        elif not Path(library).is_dir():
            found["library"] = f"The song folder is not available: {library}"
        if not videos or not Path(videos).is_absolute():
            found["videos"] = "The video folder is not set. Choose where to save the videos."
        elif not Path(Path(videos).anchor).is_dir():     # the folder itself is created when needed
            found["videos"] = f"The drive of the video folder is not available: {videos}"
        if not sf2:
            found["soundfont"] = self._downloads.get("soundfont", "The SoundFont is not set. Choose a General MIDI .sf2 file.")
        elif not sf2.is_file():
            found["soundfont"] = f"The SoundFont is not available: {sf2}"
        return found

    def problems(self, paths=None):
        found = list((self.path_problems() if paths is None else paths).values())
        found += [self._downloads.get(name, f"{get_tools.TOOLS[name].label} is missing.") for name in get_tools.PROGRAMS if not conv.find_tool(name)]
        return found

    def _prepare_tools(self):
        """Download what this computer does not have yet. The encoders can be tried once ffmpeg is there."""
        get_tools.clean()
        if os.name == "nt":
            self._downloads = {name: f"Next download: {tool.label}." for name, tool in get_tools.TOOLS.items()}
        self._get_tool("ffmpeg")
        self._probe_encoders()
        self._get_tool("fluidsynth")
        self._get_tool("soundfont")

    def _get_tool(self, name):
        if os.name != "nt" or (conv.find_tool(name) if name in get_tools.PROGRAMS else self.soundfont()):
            return
        label = get_tools.TOOLS[name].label

        def progress(percent):
            self._downloads[name] = f"Downloading {label}, needed to convert songs: {percent}%"

        progress(0)
        log.info("downloading %s", label)
        try:
            get_tools.download(name, progress=progress, stopping=lambda: self._stopping)
            log.info("%s installed", label)
        except Exception as e:
            self._downloads[name] = f"{label} could not be downloaded ({e}). Check the Internet connection, then run stop.bat and start.bat."
            log.error("%s could not be downloaded: %s", label, e)

    # ---------------------------------------------------------------- library

    def scan(self):
        with self._scan_lock:
            songs, skipped = {}, []
            library = self.settings["library"]
            if library and Path(library).is_dir():
                root, videos = Path(library), Path(self.settings["videos"])
                files = (Path(folder) / name for folder, _, names in os.walk(root) for name in names)
                for f in sorted(x for x in files if x.suffix.lower() in conv.MIDI_TYPES):
                    relative = f.relative_to(root)
                    parent = relative.parent.as_posix()
                    folder = unicodedata.normalize("NFC", "" if parent == "." else parent)
                    artist, title = conv.split_name(f)
                    if not artist and folder and self.settings["artist"] == "folder":
                        artist = conv.with_spaces(folder.rsplit("/", 1)[-1])
                    try:
                        song = Song(_short_hash(relative.as_posix()), f, conv.find_video(f, videos / relative.parent), folder, artist, title,
                                    _plain(f"{artist} {title} {folder} {f.stem}"))
                    except UnicodeError:             # Windows allows names that are not valid text
                        skipped.append(ascii(relative.as_posix()))
                        continue
                    known = self.songs.get(song.id)
                    if known:
                        song.duration, song.lyrics, song.error, song.known = known.duration, known.lyrics, known.error, known.known
                    songs[song.id] = song
            self.songs = songs
            self.scanned_at = time.monotonic()
            self.revision += 1
            self._scans += 1
            scan = self._scans
        log.info("library: %d songs", len(songs))
        if skipped:
            log.warning("skipped %d files whose names are not valid text, such as %s: rename them", len(skipped), skipped[0])
        self._spawn(lambda: self._read_details(scan))

    def _read_details(self, scan):
        """Read length and lyrics of every song in the background, reusing what is already known."""
        with self._read_lock:            # one at a time; a newer scan takes over from where this one is
            self._read_songs(scan)

    def _read_songs(self, scan):
        cache, changed = self._load("index.json"), 0
        for song in list(self.songs.values()):
            if self._stopping or scan != self._scans:
                break
            try:
                stat = song.source.stat()
                stamp = [stat.st_mtime_ns, stat.st_size]
                entry = cache.get(song.id)
                if not entry or entry["stamp"] != stamp:
                    parsed = conv.read_song(song.source)
                    entry = cache[song.id] = {"stamp": stamp, "duration": round(parsed.duration, 1), "lyrics": bool(parsed.lines), "error": ""}
                    changed += 1
                    if changed % 500 == 0:
                        self._save("index.json", cache)
                    time.sleep(0.005)     # stay out of the way while music is playing
            except Exception as e:
                entry = cache[song.id] = {"stamp": [0, 0], "duration": 0, "lyrics": False, "error": f"Unreadable file: {e}"}
                changed += 1
            song.duration, song.lyrics, song.error, song.known = entry["duration"], entry["lyrics"], entry["error"], True
        if changed:
            self._save("index.json", cache)
        self.revision += 1

    def read_now(self, songs, seconds=6):
        """Read these songs ahead of the others: the first time, thousands of them take minutes.

        VirtualDJ may keep what it is told first, and shows no progress without the length. The plugin waits 10 seconds."""
        deadline = time.monotonic() + seconds
        for song in songs:
            if self._stopping or time.monotonic() > deadline:
                return
            if not song.known:
                try:
                    parsed = conv.read_song(song.source)
                    song.duration, song.lyrics = round(parsed.duration, 1), bool(parsed.lines)
                except Exception as e:
                    song.lyrics, song.error = False, f"Unreadable file: {e}"
                song.known = True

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

    # ---------------------------------------------------------------- converted videos

    def videos(self):
        """(path, size) of the videos made by this program, also those of songs no longer in the library."""
        root, found, seen = self.settings["videos"], [], {}
        if root and Path(root).is_absolute():
            for folder, _, names in os.walk(root):
                for name in names:
                    if not name.lower().endswith(".mp4") or name.endswith(".partial.mp4"):
                        continue
                    f = Path(folder) / name
                    try:
                        stat = f.stat()
                    except OSError:
                        continue
                    stamp, known = (stat.st_mtime_ns, stat.st_size), self._ours.get(f)
                    seen[f] = known if known and known[0] == stamp else (stamp, conv.is_ours(f))
                    if seen[f][1]:
                        found.append((f, stat.st_size))
        self._ours = seen
        return found

    def clear_videos(self):
        """Delete the videos made by this program and nothing else."""
        with self._changed:
            if self._current or self._queue:
                raise RuntimeError("Songs are being converted. Stop them first.")
        root, deleted, freed, kept = Path(self.settings["videos"]), 0, 0, 0
        for f, size in self.videos():
            try:
                f.unlink()
            except OSError:                      # for example, it is playing on a deck
                kept += 1
                continue
            deleted, freed = deleted + 1, freed + size
            for folder in f.parents:             # remove the folders that are now empty
                if folder == root:
                    break
                try:
                    folder.rmdir()
                except OSError:
                    break
        self.revision += 1
        log.info("deleted %d videos (%.0f MB)%s", deleted, freed / 1e6, f", {kept} in use were kept" if kept else "")
        return {"deleted": deleted, "bytes": freed, "kept": kept}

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
            # The current conversion is enough, unless it is being stopped or would give the old result.
            outdated = force and any(self._using.get(k) != self.settings[k] for k in ("soundfont", "guide", "encoder", "artist"))
            if self._current != song_id or self._job.cancelled or outdated:
                if song_id in self._queue:
                    if not urgent:
                        return
                    self._queue.remove(song_id)
                if urgent:
                    self._put_first(song_id)
                    self._give_way()
                else:
                    self._queue.append(song_id)
            self.revision += 1
            self._changed.notify_all()

    def _put_first(self, song_id):
        """Queue a song before the batch, but after the decks that were already waiting."""
        self._queue.insert(sum(i in self._urgent for i in self._queue), song_id)

    def _give_way(self):
        """Pause the current song if only other ones are awaited by a deck: it starts again after them."""
        if self._current and self._current not in self._urgent and not self._job.cancelled and any(i in self._urgent for i in self._queue):
            if self._current not in self._queue:
                self._put_first(self._current)
            self._job.cancel()

    def watch(self, song_id):
        """A deck starts to receive this song."""
        with self._changed:
            self._watched[song_id] += 1
            waiting = song_id not in self._urgent and (song_id == self._current or song_id in self._queue)
        if waiting:                              # another deck had given up on it
            self.request(song_id, urgent=True)

    def unwatch(self, song_id, gave_up):
        """It received the song or gave up, for example because another song was loaded."""
        with self._changed:
            self._watched[song_id] -= 1
            if self._watched[song_id] > 0:
                return
            del self._watched[song_id]
            if gave_up and song_id in self._urgent:
                self._urgent.discard(song_id)
                if song_id in self._queue:
                    self._queue.remove(song_id)
                    self._put_first(song_id)
                self._give_way()
                self.revision += 1

    def wait(self, song_id, timeout):
        """Wait for a requested conversion. Return False if it is still going on."""
        with self._changed:
            return self._changed.wait_for(lambda: self._current != song_id and song_id not in self._queue, timeout)

    def _share(self, song):
        """How much of the current conversion is done, 0 to 1, judging by how long the last one took."""
        x = (time.monotonic() - self._started) / max(1, self._pace * (song.duration or USUAL_LENGTH))
        return 0.97 * x if x < 1 else 1 - 0.03 / x            # slows down near the end instead of stopping

    def progress(self, song_id):
        """Estimated progress of a conversion, 0 to 1, or None when the video is ready. Raise RuntimeError if it will not be."""
        song = self.songs[song_id]
        with self._changed:
            if self._stopping:
                raise RuntimeError("The service is stopping.")
            if self._current == song_id:
                return self._share(song)
            if song_id in self._queue:
                return 0.0
            if conv.is_ready(song.source, song.output):
                return None
            raise RuntimeError(self.failed.get(song_id, "The conversion was stopped."))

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
                self._using = settings = dict(self.settings)
                self.revision += 1
            error = None
            try:
                problems = self.problems()
                if problems:
                    raise RuntimeError(problems[0])
                cpus = conv.limit_cpus(settings["cpus"])
                encoder = conv.choose_encoder(settings["encoder"], self._encoder_works)
                conv.convert(song.source, song.output, self.soundfont(), len(cpus), encoder, self._job, settings["guide"], song.artist)
                seconds = time.monotonic() - self._started
                if song.duration:
                    self._pace = seconds / song.duration
                log.info("converted %s in %.0f s (%s)", song.source.stem, seconds, encoder)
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
        self._threads = [self._spawn(self._work), self._spawn(self._prepare_tools), self._spawn(self.scan)]

    def stop(self):
        with self._changed:
            self._stopping = True
            if self._job:
                self._job.cancel()
            self._changed.notify_all()
        dialog = self._dialog
        if dialog:
            dialog.kill()
        # The conversion and the download remove their temporary files, and the index of the songs is saved.
        deadline = time.monotonic() + STOP_WAIT
        for thread in self._threads[:2]:
            thread.join(max(0, deadline - time.monotonic()))
        if self._read_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            self._read_lock.release()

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
            queue, current, started = list(self._queue), self.songs.get(self._current), self._started
            done = self._share(current) if current else 0
            lengths = [self.songs[i].duration or USUAL_LENGTH for i in queue if i in self.songs]
            left = self._pace * (sum(lengths) + (1 - done) * ((current.duration or USUAL_LENGTH) if current else 0))
        sf2, paths = self.soundfont(), self.path_problems()
        return {"version": VERSION, "revision": self.revision, "settings": self.settings, "soundfont": sf2.name if sf2 else "", "basicSoundfont": bool(sf2) and sf2.parent == conv.BASIC_SOUNDFONT,
                "problems": self.problems(paths), "invalid": list(paths), "encoders": self.encoders, "cpuCount": os.cpu_count() or 1,
                "songs": len(self.songs),
                "current": self.describe(current) | {"seconds": round(time.monotonic() - started), "progress": round(done, 3)} if current else None,
                "left": round(left),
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
        # VirtualDJ may keep the first comment it gets, so leave out whether the song is converted: that changes.
        return s.error or ("" if not s.known else "With lyrics" if s.lyrics else "No lyrics")

    def tracks(songs):
        service.read_now(songs)
        # id, title, artist, seconds, comment, is video, is karaoke
        return tsv((s.id, s.title, s.artist, round(s.duration), comment(s), 1, 1) for s in songs)

    def media_url(s, kind="media"):
        return f"http://{HOST}:{PORT}/{kind}/{s.id}/{quote(s.output.name)}"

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

        def _live(self, s):
            """A video that is still being converted. VirtualDJ shows the share that has arrived."""
            try:
                service.progress(s.id)
            except RuntimeError as e:
                raise HttpError(502, str(e)) from None
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(live.sizes(s.duration)[1]))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            gave_up = False
            service.watch(s.id)
            try:
                live.send(self.wfile.write, s.duration, lambda: service.progress(s.id), s.output)
            except (ConnectionError, TimeoutError):
                gave_up = True
                raise
            except (RuntimeError, ValueError) as e:
                log.warning("%s was not delivered to the deck: %s", s.source.stem, e)
                self.close_connection = True          # the file is incomplete, so the player reports an error
            finally:
                service.unwatch(s.id, gave_up)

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
                f.seek(first)
                data = memoryview(f.read(last - first + 1) if self.command != "HEAD" else b"")
            # The file is closed now: a paused player must not keep the video from being rebuilt.
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(last - first + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            for start in range(0, len(data), 256 * 1024):
                self.wfile.write(data[start:start + 256 * 1024])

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
                    self._json({"total": len(found), "songs": [service.describe(s) for s in found[:50]]})
                case ["api", "videos"]:
                    sizes = [size for _, size in service.videos()]
                    self._json({"count": len(sizes), "bytes": sum(sizes)})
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
                    if conv.is_ready(s.source, s.output):         # also while it waits to be rebuilt
                        return self._send(media_url(s))
                    # After a failure, or without the length, wait for the result: then VirtualDJ can show the reason.
                    service.read_now([s])
                    in_sight = s.duration and s.id not in service.failed and not service.problems()
                    service.request(s.id, urgent=True)
                    if not service.wait(s.id, 1 if in_sight else DECK_WAIT):
                        if in_sight:
                            return self._send(media_url(s, "live"))
                        raise HttpError(409, "Still converting. Load the song again in a moment.")
                    if not conv.is_ready(s.source, s.output):
                        raise HttpError(502, service.failed.get(s.id, "The conversion was stopped."))
                    self._send(media_url(s))
                case ["live", song_id, _]:
                    self._live(song(song_id))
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
                case ["api", "browse", ("library" | "videos" | "soundfont") as kind]:
                    try:
                        self._json({"path": service.browse(kind, str(body.get("current", "")))})
                    except RuntimeError as e:
                        raise HttpError(409, str(e)) from None
                    return
                case ["api", "videos", "clear"]:
                    try:
                        self._json(service.clear_videos())
                    except RuntimeError as e:
                        raise HttpError(409, str(e)) from None
                    return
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


# ---------------------------------------------------------------- VirtualDJ plugin

def vdj_home():
    """VirtualDJ's data folder for this Windows user, or None."""
    places = []
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\VirtualDJ") as key:
                places.append(Path(winreg.QueryValueEx(key, "HomeFolder")[0]))
        except OSError:
            pass
    if os.environ.get("LOCALAPPDATA"):
        places.append(Path(os.environ["LOCALAPPDATA"]) / "VirtualDJ")
    places.append(Path.home() / "Documents" / "VirtualDJ")
    return next((p for p in places if p.is_absolute() and p.is_dir()), None)


def install_plugin(home, source=PLUGIN):
    """Copy the plugin into VirtualDJ if it is missing there or differs from ours. Never stops the service."""
    if not home:
        log.warning("plugin not installed: VirtualDJ was not found for this Windows user")
        return
    target = home / "Plugins64" / "OnlineSources" / source.name
    try:
        installed = target.read_bytes() if target.exists() else None
        if not source.exists():
            if installed is None:
                log.warning("plugin not installed: build it first with plugin\\build.ps1")
            return
        wanted = source.read_bytes()
        if installed == wanted:
            log.info("plugin: already installed in VirtualDJ")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        try:
            partial.write_bytes(wanted)
            os.replace(partial, target)          # VirtualDJ never sees half a file
        finally:
            partial.unlink(missing_ok=True)
        log.info("plugin %s in %s. Restart VirtualDJ if it is open.", "updated" if installed else "installed", target.parent)
    except PermissionError:
        log.warning("plugin not updated: close VirtualDJ, then run stop.bat and start.bat")
    except OSError as e:
        log.warning("plugin not installed: %s", e)


# ---------------------------------------------------------------- start and stop

def _ask(path, post=False, timeout=3):
    request = urllib.request.Request(PANEL + path, b"{}" if post else None, {"X-VDJ-Karaoke": "1"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as r:
        return json.load(r)


def _running(timeout=3):
    """Is this program, and not another one, answering on the port?"""
    try:
        return "encoders" in _ask("api/state", timeout=timeout)
    except (OSError, ValueError):
        return False


def _port_free():
    with socket.socket() as s:                   # quicker than waiting for a refused connection
        try:
            s.bind((HOST, PORT))
            return True
        except OSError:
            return False


def start_in_background():
    """Start the service without a window and return once it answers."""
    if not _port_free() and _running():
        print(f"Already running: {PANEL}")
        return
    output = conv.BASE / "data" / "start.log"
    output.parent.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    with open(output, "wb") as f:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=conv.BASE, stdin=subprocess.DEVNULL,
                                   stdout=f, stderr=subprocess.STDOUT, creationflags=flags)
    deadline = time.monotonic() + START_WAIT
    while not _running(timeout=0.5):
        if process.poll() is not None:
            sys.exit("VDJ Karaoke could not start.\n" + output.read_text(encoding="utf-8", errors="replace").strip())
        if time.monotonic() > deadline:
            process.kill()
            sys.exit(f"VDJ Karaoke did not answer within {START_WAIT} seconds. See {output.parent}.")
        time.sleep(0.1)
    print(f"VDJ Karaoke is running: {PANEL}")


def stop_running():
    """Stop the service started by start.bat, from another process."""
    if _port_free():
        print("VDJ Karaoke is not running.")
        return
    if not _running():
        sys.exit(f"Port {PORT} is used by another program.")
    _ask("api/shutdown", post=True)
    deadline = time.monotonic() + START_WAIT
    while not _port_free():
        if time.monotonic() > deadline:
            sys.exit("VDJ Karaoke is still stopping. Try again in a moment.")
        time.sleep(0.1)
    print("VDJ Karaoke has stopped.")


def main():
    p = argparse.ArgumentParser(description="Local service for karaoke videos in VirtualDJ.")
    p.add_argument("--open", action="store_true", help="open the control panel in the browser")
    p.add_argument("--background", action="store_true", help="start the service without a window, then return")
    p.add_argument("--stop", action="store_true", help="stop the running service")
    args = p.parse_args()
    if args.stop:
        return stop_running()
    if args.background:
        start_in_background()
        if args.open:
            webbrowser.open(PANEL)
        return
    service = Service(conv.BASE / "data")
    try:
        server = Server((HOST, PORT), make_handler(service, lambda: threading.Thread(target=server.shutdown).start()))
    except OSError:
        if not _running():
            sys.exit(f"Port {PORT} is used by another program.")
        print(f"Already running: {PANEL}")
        if args.open:
            webbrowser.open(PANEL)
        return
    log.setLevel(logging.INFO)
    file_log = logging.handlers.RotatingFileHandler(service.data / "server.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    for handler in (file_log, _Memory(service.messages)):
        log.addHandler(handler)
    install_plugin(vdj_home())
    service.start()
    print(f"VDJ Karaoke {VERSION} is running: {PANEL}\nPress Ctrl+C to stop.", flush=True)
    if args.open:
        webbrowser.open(PANEL)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
        server.server_close()


if __name__ == "__main__":
    main()
