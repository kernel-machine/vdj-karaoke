"""Convert MIDI/KAR backing tracks to karaoke MP4 videos.

Usage:  python convert.py "C:\\Karaoke"           (a folder or single files)
        python convert.py song.kar --force       (rebuild an existing video)

Needs ffmpeg and FluidSynth, in tools/ or on PATH, and a .sf2 SoundFont in this folder.
"""
import math
import argparse
import bisect
import ctypes
import functools
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

BASE = Path(__file__).resolve().parent
BASIC_SOUNDFONT = BASE / "tools" / "soundfont"
log = logging.getLogger("vdj-karaoke")
MIDI_TYPES = (".mid", ".midi", ".kar", ".rmi")
W, H, FPS = 1280, 720, 30
TAIL = 2.0            # seconds kept after the last event for the reverb to fade
LONG_GAP = 6.0        # lyrics disappear during longer gaps and return with a countdown
LEAD_IN = 4.0         # how early lyrics reappear after a long gap
MAX_LENGTH = 3600     # seconds; one damaged time value can ask for a video of many hours
LOUDNESS = -14.0      # integrated loudness (LUFS), the same for every song
# Lower priority: converting must not take CPU time away from VirtualDJ.
PROCESS_FLAGS = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
TOOL_TIMEOUT = 900       # seconds before a stuck tool is stopped
REPLACE_TIMEOUT = 10     # seconds to wait for a player to close the video that is being rebuilt
ENCODERS = {                                     # "auto" takes the first that works
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p3", "-cq", "23"],      # p4 took longer for the same picture and size
    "quicksync": ["-c:v", "h264_qsv", "-global_quality", "23"],
    "cpu": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "2"],
}
PIXEL_FORMATS = {"quicksync": "nv12"}            # yuv420p for the others
MAX_HARDWARE_JOBS = 4                            # graphics drivers limit how many videos are encoded at once
JOINING = (65, 68, 84, 126)                       # MIDI controllers: portamento, legato, portamento from, mono
MAX_SYNTHS = 1                                    # more save under 1 s, but each one loads the instruments again
GUIDE = ("normal", "low", "off")                  # the instrument that plays the singer's part
GUIDE_LOW = -15                                   # its loudness against the rest of the music, in LU
MARK = "Made by VDJ Karaoke"                      # written in every video: only these may ever be deleted
OUTLINE = "&H00200808"                            # colour around the letters
CREDITS = re.compile(r"all\s*rights\s*reserved|^\s*(\(c\)|©|copyright)", re.I)


# ---------------------------------------------------------------- MIDI parsing

@dataclass
class Syllable:
    start: float
    text: str
    end: float = 0.0


@dataclass
class Song:
    duration: float
    lines: list = field(default_factory=list)   # list of lists of Syllable
    guide: set = field(default_factory=set)     # where the note velocities of the guide melody are in the file
    others: set = field(default_factory=set)    # and those of all the other notes


def _varlen(d, o):
    v = 0
    while True:
        b = d[o]
        o += 1
        v = v << 7 | b & 0x7F
        if b < 0x80:
            return v, o


def _read_events(d):
    """Return (division, tempos, texts, notes, starts, last_tick, joined); all times are in ticks.

    'joined' has the channels in which one note may change how another sounds.
    """
    if d[:4] == b"RIFF":                         # .rmi: MIDI inside a RIFF container
        d = d[d.index(b"MThd"):]
    if d[:4] != b"MThd":
        raise ValueError("not a MIDI file")
    header_size = struct.unpack(">I", d[4:8])[0]
    division = struct.unpack(">H", d[12:14])[0]
    o = 8 + header_size
    tempos, texts, notes, starts, last_tick, joined = [], [], [], [], 0, {9}      # drums: one hi-hat stops the other
    while o + 8 <= len(d):
        kind, size = struct.unpack(">4sI", d[o:o + 8])
        o += 8
        end = min(o + size, len(d))
        if kind != b"MTrk":
            o = end
            continue
        t = status = 0
        held = {}
        try:
            while o < end:
                delta, o = _varlen(d, o)
                t += delta
                b = d[o]
                if b == 0xFF:
                    meta = d[o + 1]
                    size, o = _varlen(d, o + 2)
                    data = d[o:o + size]
                    o += size
                    if meta == 0x51 and len(data) == 3:
                        tempos.append((t, int.from_bytes(data, "big")))
                    elif meta in (1, 5):
                        texts.append((t, meta, data))
                    elif meta == 0x2F:
                        break
                elif b in (0xF0, 0xF7):
                    size, o = _varlen(d, o + 1)
                    o += size
                else:
                    if b >= 0x80:
                        status = b
                        o += 1
                    command, channel = status >> 4, status & 15
                    if command in (8, 9):
                        key = (channel, d[o])
                        if key in held:
                            notes.append((channel, held.pop(key), t))
                        if command == 9 and d[o + 1]:
                            held[key] = t
                            starts.append((channel, t, o + 1))
                    elif command == 11 and d[o] in JOINING:
                        joined.add(channel)
                    o += 1 if command in (12, 13) else 2
        except IndexError:
            pass                                 # truncated track: keep what was read
        last_tick = max(last_tick, t)
        o = end
    return division, sorted(tempos), texts, notes, starts, last_tick, joined


def _make_clock(division, tempos):
    """Return a tick -> seconds function that follows tempo changes."""
    if division & 0x8000:                        # SMPTE time
        fps = 256 - (division >> 8)
        return lambda t: t / ((29.97 if fps == 29 else fps) * (division & 0xFF))
    if not tempos or tempos[0][0] > 0:
        tempos = [(0, 500000)] + tempos
    ticks, seconds, usecs = [], [], []
    s = 0.0
    for t, u in tempos:
        if ticks:
            s += (t - ticks[-1]) * usecs[-1] / division / 1e6
        ticks.append(t)
        seconds.append(s)
        usecs.append(u)

    def clock(t):
        i = bisect.bisect_right(ticks, t) - 1
        return seconds[i] + (t - ticks[i]) * usecs[i] / division / 1e6
    return clock


def _find_guide(starts, raw_lines, clock):
    """Positions of the notes that double the singer. Empty unless it is clear which ones they are."""
    syllables = sorted({clock(t) for r in raw_lines for t, _ in r})
    if len(syllables) < 20:
        return set()
    sung = sorted((clock(r[0][0]) - 0.1, clock(r[-1][0]) + 1) for r in raw_lines)

    def matching(times, others):
        """Share of these times that have one of the others close by: files are often some 30 ms out."""
        count = 0
        for t in times:
            i = bisect.bisect(others, t)
            count += any(abs(x - t) < 0.12 for x in others[max(0, i - 1):i + 1])
        return count / len(times)

    channels = {}
    for channel, tick, position in starts:
        t = clock(tick)
        i = bisect.bisect(sung, (t, math.inf))
        if channel != 9 and any(a <= t <= b for a, b in sung[max(0, i - 3):i]):      # 9 is the drums; a solo is not sung
            channels.setdefault(channel, []).append((t, position))
    scores = []
    for channel, notes in channels.items():
        times = sorted({t for t, _ in notes})
        if len(notes) <= 1.35 * len(times):                          # a voice, not chords
            scores.append((min(matching(syllables, times), matching(times, syllables)), channel))
    scores.sort(reverse=True)
    found = {channel for score, channel in scores if score >= 0.85}  # second voices too
    if scores and not found:
        (best, channel), second = scores[0], scores[1][0] if len(scores) > 1 else 0
        # By convention many karaoke files have the melody on channel 4, which is 3 here.
        if best >= (0.5 if channel == 3 else 0.7) and best - second >= 0.15:
            found = {channel}
    return {position for channel in found for _, position in channels[channel]}


def silence(data, positions):
    """The MIDI file without these notes: a note with velocity 0 does not sound."""
    data = bytearray(data[data.index(b"MThd"):])
    for position in positions:
        data[position] = 0
    return bytes(data)


def _decode(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp1252", "replace")


def read_song(path):
    division, tempos, texts, notes, starts, last_tick, _ = _read_events(Path(path).read_bytes())
    clock = _make_clock(division, tempos)
    # Words are stored as "lyric" (5) or "text" events (1, typical of .kar): use the richer set.
    by_type = {k: [(t, _decode(b)) for t, m, b in texts if m == k and not b.startswith(b"@")] for k in (1, 5)}
    chosen = max(by_type.values(), key=len)
    if len(chosen) < 10:
        chosen = []
    chosen.sort(key=lambda x: x[0])

    raw_lines, current = [], []
    for t, text in chosen:
        for piece in re.split(r"([\\/\r\n]+)", text):
            if not piece:
                continue
            if re.fullmatch(r"[\\/\r\n]+", piece):
                if current:
                    raw_lines.append(current)
                current = []
            else:
                current.append((t, re.sub(r"[\x00-\x1f]", "", piece)))
    if current:
        raw_lines.append(current)
    raw_lines = [r for r in raw_lines
                 if "".join(x for _, x in r).strip() and not CREDITS.search("".join(x for _, x in r))]

    # The channel whose notes line up with the syllables is the melody: it gives real syllable lengths.
    onsets = {t for r in raw_lines for t, _ in r}
    by_channel = {}
    for channel, a, b in notes:
        by_channel.setdefault(channel, {})[a] = b
    melody = max(by_channel.values(), key=lambda n: len(onsets & n.keys()), default={})
    if len(onsets & melody.keys()) < 0.6 * len(onsets):
        melody = {}

    guide = _find_guide(starts, raw_lines, clock)
    duration = clock(last_tick) + TAIL
    if duration > MAX_LENGTH:
        raise ValueError(f"it would last {duration / 60:.0f} minutes, so the file is probably damaged")
    song = Song(duration, guide=guide, others={position for _, _, position in starts} - guide)
    for r in raw_lines:
        line = []
        for i, (t, text) in enumerate(r):
            start = clock(t)
            following = clock(r[i + 1][0]) if i + 1 < len(r) else None
            end = clock(melody[t]) if t in melody else start + (0.6 if following is None else 1.5)
            if following is not None:
                end = min(end, following)
                if following - end < 0.25:       # no stutter between connected syllables
                    end = following
            line.append(Syllable(start, text, max(end, start + (0.05 if following is None else 0))))
        song.lines += _split_line(line)
    # Some files open with the title as lyrics, long before the singing: the title screen covers that.
    for i, (a, b) in enumerate(zip(song.lines, song.lines[1:]), 1):
        if a[0].start > 3:
            break
        if b[0].start - a[-1].end > LONG_GAP:
            del song.lines[:i]
            break
    for a, b in zip(song.lines, song.lines[1:]):
        a[-1].end = min(a[-1].end, max(b[0].start, a[-1].start))
    return song


# ---------------------------------------------------------------- video text

def _text_width(text):
    """Rough width in ems for Arial bold, good enough to decide line breaks."""
    return sum(0.3 if c in " .,'!ilIjft" else 0.72 if c.isupper() else 0.57 for c in text)


def _split_line(line, limit=19.5):
    text = "".join(s.text for s in line)
    if _text_width(text) <= limit:
        return [line]
    breaks = [i for i in range(1, len(line)) if line[i].text[:1] == " " or line[i - 1].text[-1:] == " "]
    if not breaks:
        return [line]
    half = _text_width(text) / 2
    i = min(breaks, key=lambda i: abs(_text_width("".join(s.text for s in line[:i])) - half))
    return _split_line(line[:i], limit) + _split_line(line[i:], limit)


def _timestamp(s):
    cs = max(0, round(s * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _escape(s):
    return s.replace("\\", "").replace("{", "(").replace("}", ")")


def _karaoke_tags(line, shown_at):
    """Line text with \\kf tags; 'shown_at' is when the line appears."""
    out, now = [], round(shown_at * 100)
    for i, s in enumerate(line):
        text = _escape(s.text)
        if i == 0:
            text = text.lstrip()
        if i == len(line) - 1:
            text = text.rstrip()
        a, b = round(s.start * 100), round(s.end * 100)
        if a > now:
            out.append(f"{{\\k{a - now}}}")
            now = a
        out.append(f"{{\\kf{max(0, b - now)}}}{text}")
        now = max(now, b)
    return "".join(out)


def build_ass(song, artist, title):
    """Return two ASS files and the set of frames in which the first one changes.

    Drawing text is slow and libass draws all of it again on every frame. So 'still' has everything that seldom changes,
    with the line being sung as a dark shape, and is drawn only on those frames. 'sung' has just the colours of that line.
    """
    style = f"Arial,{{}},{{}},{{}},{OUTLINE},&H80000000,1,0,0,0,100,100,0,0,1,{{}},{{}},5,30,30,30,1"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Current,{style.format(66, OUTLINE, OUTLINE, 4, 2)}
Style: Sung,{style.format(66, '&H0000D7FF', '&H00FFFFFF', 0, 0)}
Style: Next,{style.format(50, '&H00D8C8C0', '&H00D8C8C0', 3, 2)}
Style: Title,{style.format(78, '&H00FFFFFF', '&H00FFFFFF', 4, 2)}
Style: Artist,{style.format(50, '&H0000D7FF', '&H0000D7FF', 3, 2)}

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    still, sung, changes = [header], [header], set()

    def add(a, b, style_name, text, layer=0, moving=(0, 0)):
        """'moving' is for how many seconds the text moves or fades, after it appears and before it goes."""
        if b - a >= 0.02:
            when = f"Dialogue: {layer},{_timestamp(a)},{_timestamp(b)}"
            still.append(f"{when},{style_name},,0,0,0,,{text}\n")
            if style_name == "Current":
                sung.append(f"{when},Sung,,0,0,0,,{text}\n")
            for start, end in ((a, a + moving[0]), (b - moving[1], b)):      # one frame more on each side, for the rounding
                changes.update(range(max(0, math.floor(start * FPS) - 1), math.ceil(end * FPS) + 2))

    lines = song.lines
    n = len(lines)
    # Interval in which each line is the one being sung.
    begin, finish = [0.0] * n, [0.0] * n
    for i, line in enumerate(lines):
        start = line[0].start
        previous_end = lines[i - 1][-1].end if i else 0.0
        if i == 0 or start - previous_end > LONG_GAP:
            begin[i] = max(0.0, start - LEAD_IN)
            if i:
                finish[i - 1] = previous_end + 1.0
        else:
            begin[i] = finish[i - 1] = min(previous_end + 0.15, start)
    if n:
        finish[-1] = min(song.duration, lines[-1][-1].end + 2.0)

    title_end = max(0.0, begin[0] - 0.2) if n else song.duration
    if title_end > 1:
        add(0, title_end, "Title", f"{{\\pos({W // 2},320)\\fad(400,300)}}{_escape(title)}", moving=(0.4, 0.3))
        add(0, title_end, "Artist", f"{{\\pos({W // 2},430)\\fad(400,300)}}{_escape(artist)}", moving=(0.4, 0.3))

    x = W // 2
    rows = (270, 400, 490)
    for i, line in enumerate(lines):
        new_block = i == 0 or begin[i] > finish[i - 1] + 0.01
        fade = "\\fad(250,0)" if new_block else ""
        motion = f"{fade}\\pos({x},{rows[0]})" if new_block else f"\\move({x},{rows[0] + 45},{x},{rows[0]},0,150)"
        moving = (0.25 if new_block else 0.15, 0)
        add(begin[i], finish[i], "Current", f"{{{motion}}}{_karaoke_tags(line, begin[i])}", 1, moving)
        # The next two lines, as long as they belong to the same block.
        for k in (1, 2):
            if i + k >= n or any(begin[j] > finish[j - 1] + 0.01 for j in range(i + 1, i + k + 1)):
                break
            text = _escape("".join(s.text for s in lines[i + k]).strip())
            add(begin[i], finish[i], "Next", f"{{{fade}\\pos({x},{rows[k]})}}{text}", moving=moving)
        if new_block:                            # countdown before the singer comes in
            start = line[0].start
            for k in (3, 2, 1):
                if start - k >= begin[i]:
                    add(start - k, start - k + 1, "Artist", f"{{\\pos({x},170)}}{' '.join('●' * k)}")
    return "".join(still), "".join(sung), changes


# ---------------------------------------------------------------- CPU budget

def _cpus_by_power():
    """Logical CPU numbers, least powerful cores first (Intel E-cores before P-cores)."""
    everything = list(range(os.cpu_count() or 1))
    if os.name != "nt" or len(everything) > 64:
        return everything
    query = ctypes.windll.kernel32.GetSystemCpuSetInformation
    size = ctypes.c_ulong(0)
    query(None, 0, ctypes.byref(size), None, 0)
    buffer = ctypes.create_string_buffer(size.value)
    if not size.value or not query(buffer, size, ctypes.byref(size), None, 0):
        return everything
    found, o = [], 0
    while o + 19 <= size.value:
        entry_size = struct.unpack_from("<I", buffer.raw, o)[0]
        found.append((buffer.raw[o + 18], -buffer.raw[o + 14]))    # efficiency class, CPU number
        o += entry_size or size.value
    return [-cpu for _, cpu in sorted(found)] or everything


def limit_cpus(count):
    """Confine this process, and every tool it starts, to 'count' logical CPUs. Return the CPUs used."""
    cpus = _cpus_by_power()
    cpus = cpus[:max(1, min(count, len(cpus)))]
    if os.name == "nt" and max(cpus) < 64:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        if not kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), sum(1 << c for c in cpus)):
            raise OSError("could not limit CPU usage")
    return cpus


def keep_speed(process):
    """Ask Windows not to slow this process down to save energy, as it does on battery. Its priority and CPUs stay the same."""
    if os.name != "nt":
        return
    set_information = ctypes.windll.kernel32.SetProcessInformation
    set_information.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    # ProcessPowerThrottling: version 1, control the execution speed, never throttle it. An older Windows refuses: nothing changes.
    set_information(int(process._handle), 4, (ctypes.c_ulong * 3)(1, 1, 0), 12)


# ---------------------------------------------------------------- rendering

class Cancelled(Exception):
    """The conversion was stopped on purpose."""


class Job:
    """Runs the external tools of one conversion, so that they can all be stopped together."""

    def __init__(self):
        self.folder = None
        self.cancelled = False
        self.steps = []                          # (what, start, end) of each tool, in seconds
        self._started = time.monotonic()
        self._processes = set()
        self._lock = threading.Lock()

    def run(self, cmd):
        name = cmd[0]
        start = time.monotonic()
        with self._lock:
            if self.cancelled:
                raise Cancelled()
            process = subprocess.Popen([str(find_tool(name) or name), *map(str, cmd[1:])], cwd=self.folder, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=PROCESS_FLAGS)
            self._processes.add(process)
        keep_speed(process)
        try:
            output = process.communicate(timeout=TOOL_TIMEOUT)[0].decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise RuntimeError(f"{name} did not finish within {TOOL_TIMEOUT} seconds") from None
        finally:
            with self._lock:
                self._processes.discard(process)
        if self.cancelled:
            raise Cancelled()
        if process.returncode:
            raise RuntimeError(f"{name} failed (exit code {process.returncode}): {output.strip()[-600:]}")
        self.steps.append((f"{name} {Path(cmd[-1]).name}", start - self._started, time.monotonic() - self._started))
        return output

    def timings(self):
        """When each tool started and ended, to see what a slow conversion waits for."""
        return ", ".join(f"{what} {a:.1f}-{b:.1f}" for what, a, b in sorted(self.steps, key=lambda step: step[1]))

    def cancel(self):
        with self._lock:
            self.cancelled = True
            for process in self._processes:
                process.kill()


# What ffmpeg must say about itself: other programs may have put an old or reduced one on PATH.
FFMPEG_NEEDS = {"filter=ass": "Filter ass", "filter=gradients": "seed", "filter=amix": "normalize", "encoder=libx264": "Encoder libx264"}


def _complete_ffmpeg(path):
    """Does this ffmpeg have everything that a conversion uses?"""
    try:
        return all(text in subprocess.run([path, "-hide_banner", "-h", topic], stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                          creationflags=PROCESS_FLAGS).stdout.decode("utf-8", "replace") for topic, text in FFMPEG_NEEDS.items())
    except (OSError, subprocess.TimeoutExpired):
        return False


@functools.lru_cache(maxsize=None)
def find_tool(name):
    """Path of an external tool: the copy in tools/ first, then PATH."""
    ours = next((BASE / "tools").glob(f"**/{name}.exe"), None)
    if ours:
        return ours
    found = shutil.which(name)
    if found and name == "ffmpeg" and not _complete_ffmpeg(found):
        log.warning("%s is too old or lacks some features: not used", found)
        return None
    return found


def find_soundfont():
    """The user's SoundFont in this folder, else the basic one that get_tools.py downloads."""
    return next((f for folder in (BASE, BASIC_SOUNDFONT) for f in sorted(folder.glob("*.sf[23]"))), None)


def split_notes(data, parts):
    """The MIDI file as several ones that sound the same when they are played together, for more than one synthesizer."""
    data = data[data.index(b"MThd"):]
    *_, starts, _, joined = _read_events(data)
    channels = {}
    for channel, _, position in starts:
        key = None if channel in joined else data[position - 1]      # the same note again stops the one before
        channels.setdefault(channel, {}).setdefault(key, set()).add(position)
    groups = [set() for _ in range(max(1, min(parts, len(starts) // 200)))]
    # Share out each channel: a few long notes of one instrument may cost more than all the others.
    for keys in sorted(channels.values(), key=lambda keys: -sum(map(len, keys.values()))):
        share = [0] * len(groups)
        for positions in sorted(keys.values(), key=len, reverse=True):
            i = min(range(len(groups)), key=lambda i: (share[i], len(groups[i])))
            share[i] += len(positions)
            groups[i] |= positions
    everything = set().union(*groups)
    return [silence(data, everything - group) for group in groups]


def _synthesize(job, name, sf2, cpus):
    """Play NAME.mid into NAME.wav and return its loudness."""
    def play(part):
        job.run(["fluidsynth", "-ni", "-o", "synth.dynamic-sample-loading=1", "-o", "synth.lock-memory=0", "-o", "synth.cpu-cores=1",
                 "-g", "0.4", "-r", "48000", "-O", "float", "-T", "wav", "-F", f"{part}.wav", sf2, f"{part}.mid"])
        if not (job.folder / f"{part}.wav").exists():
            raise RuntimeError("FluidSynth produced no audio")

    # With more than one synthesizer each plays a part of the notes: one alone uses little more than one CPU.
    parts = []
    for i, data in enumerate(split_notes((job.folder / f"{name}.mid").read_bytes(), min(MAX_SYNTHS, cpus))):
        parts.append(f"{name}{i}")
        (job.folder / f"{name}{i}.mid").write_bytes(data)
    with ThreadPoolExecutor(len(parts)) as pool:
        list(pool.map(play, parts))
    log = job.run(["ffmpeg", "-hide_banner", "-nostats", "-y", *(x for part in parts for x in ("-i", f"{part}.wav")), "-filter_complex",
                   f"amix=inputs={len(parts)}:normalize=0,ebur128=framelog=quiet", "-c:a", "pcm_f32le", f"{name}.wav"])
    for part in parts:
        (job.folder / f"{part}.wav").unlink()
    levels = re.findall(r"I:\s+(-?[\d.]+) LUFS", log)
    return float(levels[-1]) if levels else -70


def _render_audio(job, source, song, sf2, cpus, guide):
    data = source.read_bytes()
    if not song.others:
        guide = "normal"                         # the melody is all there is
    (job.folder / "a.mid").write_bytes(silence(data, () if guide == "normal" else song.guide))
    apart = guide == "low" and song.guide
    if apart:
        # On its own, because files differ by 20 dB in how loud it is. One that is already soft stays as it is.
        (job.folder / "g.mid").write_bytes(silence(data, song.others))
    with ThreadPoolExecutor(2) as pool:
        guide_level = pool.submit(_synthesize, job, "g", sf2, 1) if apart else None
        level = _synthesize(job, "a", sf2, cpus)
    if level <= -60:
        raise RuntimeError("the generated audio is silent")
    inputs, mix = ["-i", "a.wav"], "[0:a]"
    if apart:
        gain = min(0, level + GUIDE_LOW - guide_level.result())
        inputs += ["-i", "g.wav"]
        mix = f"[1:a]volume={gain:.2f}dB[g];[0:a][g]amix=inputs=2:normalize=0,"
    job.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex",
             f"{mix}volume={LOUDNESS - level:.2f}dB,alimiter=limit=0.89:level=0,apad,atrim=0:{song.duration:.3f}",
             "-c:a", "aac", "-aac_coder", "fast", "-b:a", "256k", "a.m4a"])


def _render_background(job):
    # One shared image: every segment must have exactly the same background.
    gradient = f"gradients=s={W}x{H}:c0=0x1a1440:c1=0x05050f:x0=0:y0=0:x1={W}:y1={H}:n=2:seed=1"
    job.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", gradient, "-frames:v", "1", "bg.png"])


def encoder_works(encoder):
    """Encode a few frames: being listed by ffmpeg does not mean the hardware is there."""
    try:
        Job().run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=s={W}x{H}:r={FPS}", "-frames:v", "5",
                   "-pix_fmt", PIXEL_FORMATS.get(encoder, "yuv420p"), *ENCODERS[encoder], "-f", "null", "-"])
        return True
    except (RuntimeError, OSError):
        return False


def choose_encoder(wanted, works=encoder_works):
    """Resolve 'auto' and replace unavailable hardware with the CPU."""
    if wanted == "auto":
        return next((name for name in ENCODERS if name == "cpu" or works(name)), "cpu")
    if wanted == "cpu" or works(wanted):
        return wanted
    log.warning("%s is not available on this computer: using the CPU", wanted)
    return "cpu"


def _sum(terms):
    """Add expressions two by two: ffmpeg refuses 'a+b+c...' with more than about 100 of them, which it nests in each other."""
    half = len(terms) // 2
    return f"({_sum(terms[:half])}+{_sum(terms[half:])})" if half else terms[0]


def _select(changes, first_frame, frames, most=400):
    """Expression for ffmpeg's select filter: the frames of this segment in which the still text changes, or a few more."""
    # The first starts the segment and the last ends it: without the last one ffmpeg would wait for another forever.
    wanted = sorted({0, frames - 1} | {n - first_frame for n in changes if first_frame <= n < first_frame + frames})
    gap = 1
    while True:
        runs = []
        for n in wanted:
            if runs and n - runs[-1][1] <= gap:
                runs[-1][1] = n
            else:
                runs.append([n, n])
        if len(runs) <= most:                    # Windows limits the length of a command
            return _sum([f"between(n,{a},{b})" for a, b in runs])
        gap *= 2


def _render_segment(job, i, first_frame, frames, encoder, changes):
    # Convert the still background once, before looping it, instead of on every frame. An image has a time base of 1/25:
    # without settb the times would be rounded to 25 frames per second. 'fps' repeats the still text without drawing it again.
    job.run(["ffmpeg", "-v", "error", "-y", "-i", "bg.png", "-vf",
             f"format=yuv420p,loop={frames - 1}:1:0,settb=1/{FPS},setpts=N+{first_frame},"
             f"select='{_select(changes, first_frame, frames)}',ass=still.ass,fps={FPS},ass=sung.ass,setpts=N,"
             f"format={PIXEL_FORMATS.get(encoder, 'yuv420p')}",
             "-frames:v", frames, "-r", FPS, *ENCODERS[encoder], "-g", FPS, f"v{i}.mp4"])


def _render_video(job, duration, cpus, encoder, changes):
    """Render the segments in parallel and return how many there are."""
    total = round(duration * FPS)
    parts = max(1, min(8 if encoder == "cpu" else MAX_HARDWARE_JOBS, cpus, total // (FPS * 10)))
    bounds = [total * i // parts for i in range(parts + 1)]
    try:
        with ThreadPoolExecutor(parts) as pool:
            for segment in [pool.submit(_render_segment, job, i, bounds[i], bounds[i + 1] - bounds[i], encoder, changes) for i in range(parts)]:
                segment.result()
    except RuntimeError as e:
        if encoder == "cpu":
            raise
        # Start over: segments from different encoders cannot be joined without re-encoding.
        log.warning("%s failed, retrying on the CPU: %s", encoder, e)
        return _render_video(job, duration, cpus, "cpu", changes)
    return parts


def with_spaces(name, hyphens=1):
    """'Il-mio-canto-libero' with spaces. Hyphens stay if they are fewer than 'hyphens' or than the spaces: 'Jean-Michel Jarre'."""
    plain = " ".join(name.replace("_", " ").split())
    if plain.count("-") >= max(hyphens, plain.count(" ") + 1):
        plain = " ".join(plain.replace("-", " ").split())
    return plain or name


def split_name(path):
    """Artist and title from an 'Artist - Title' or 'Artist--Title' file name."""
    name = unicodedata.normalize("NFC", Path(path).stem)
    parts = re.fullmatch(r"(.*?\w.*?)(\s+-\s+|\s*--+\s*)(.*\w.*)", name.replace("_", " "))
    if not parts:
        return "", with_spaces(name)
    # Around ' - ' one hyphen may belong to the name, as in 'AC-DC - Thunderstruck'. Who writes '--' uses them as spaces.
    hyphens = 1 if "--" in parts[2] else 2
    return with_spaces(parts[1], hyphens), with_spaces(parts[3], hyphens)


def video_name(source):
    """File name of the video. 'Song.mid' and 'Song.kar' in one folder must not overwrite each other."""
    twins = [e for e in MIDI_TYPES if e != source.suffix.lower() and source.with_suffix(e).exists()]
    return unicodedata.normalize("NFC", source.stem) + (f" ({source.suffix[1:].lower()})" if twins else "") + ".mp4"


def find_video(source, folder):
    """Where the video of this song is, or will be."""
    output = folder / video_name(source)
    plain = folder / (unicodedata.normalize("NFC", source.stem) + ".mp4")
    # It was converted before another song with the same name arrived: the video keeps its song.
    if output != plain and not output.exists() and is_ours(plain, source.name):
        try:
            plain.rename(output)
        except OSError:
            pass                                 # in use: next time
    return output


def is_ready(source, output):
    try:
        return output.stat().st_mtime >= source.stat().st_mtime
    except OSError:
        return False


def _mark(source_name):
    return f'{MARK} from "{source_name}"'


def is_ours(video, source_name=None):
    """Was this MP4 made by this program (and from this file)? The mark is in its 'moov' box, which holds the tags."""
    mark = _mark(source_name) if source_name else MARK
    try:
        with open(video, "rb") as f:
            while len(head := f.read(8)) == 8:
                size, kind = struct.unpack(">I4s", head)
                if kind == b"moov":
                    return mark.encode("utf-8", "replace") in f.read(size - 8)
                if size < 8:                     # 64-bit or open-ended box: we never write one before 'moov'
                    return False
                f.seek(size - 8, 1)
    except (OSError, ValueError):
        pass
    return False


def _publish(job, partial, output, source_time):
    """Put the finished video in its place: it only appears once it is complete."""
    # is_ready() compares the dates, and that of the song may be in the future. Some drives round to 2 seconds.
    if source_time > partial.stat().st_mtime_ns:
        os.utime(partial, ns=(source_time + 2 * 10**9,) * 2)
    deadline = time.monotonic() + REPLACE_TIMEOUT
    while True:
        try:
            return os.replace(partial, output)
        except PermissionError:                  # Windows does not replace a file that is open
            if job.cancelled:
                raise Cancelled() from None
            if time.monotonic() > deadline:
                raise RuntimeError("the old video is in use. Close the program that is playing it, then rebuild it") from None
            time.sleep(0.25)


def convert(source, output, sf2, cpus, encoder="cpu", job=None, guide="low", artist=""):
    """'artist' is used when the file name does not tell it."""
    job = job or Job()
    source_time = source.stat().st_mtime_ns
    song = read_song(source)
    named, title = split_name(source)
    artist = named or artist
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.stem + ".partial.mp4")
    with tempfile.TemporaryDirectory(prefix="karaoke-", ignore_cleanup_errors=True) as t:
        job.folder = Path(t)
        still, sung, changes = build_ass(song, artist, title)
        (job.folder / "still.ass").write_text(still, encoding="utf-8")
        (job.folder / "sung.ass").write_text(sung, encoding="utf-8")
        _render_background(job)
        with ThreadPoolExecutor(1) as pool:
            audio = pool.submit(_render_audio, job, source, song, sf2, cpus, guide)
            parts = _render_video(job, song.duration, cpus, encoder, changes)
            audio.result()
        (job.folder / "l.txt").write_text("".join(f"file v{i}.mp4\n" for i in range(parts)))
        try:
            job.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-i", "l.txt", "-i", "a.m4a", "-map", "0:v", "-map", "1:a",
                     "-c", "copy", "-metadata", f"title={title}", "-metadata", f"artist={artist}", "-metadata", f"comment={_mark(source.name)}",
                     "-movflags", "+faststart", partial])
            _publish(job, partial, output, source_time)
        finally:
            partial.unlink(missing_ok=True)
    log.info("steps of %s, %d CPUs, %s, SoundFont of %.0f MB: %s", source.stem, cpus, encoder,
             sf2.stat().st_size / 1e6 if sf2 else 0, job.timings())
    return song


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    p = argparse.ArgumentParser(description="Convert MIDI/KAR backing tracks to karaoke MP4 videos.")
    p.add_argument("sources", nargs="+", type=Path, help="MIDI/KAR files or folders")
    p.add_argument("--output", type=Path, default=BASE / "Karaoke Videos")
    p.add_argument("--sf2", type=Path, help="SoundFont to use (default: the first .sf2 in this folder)")
    p.add_argument("--force", action="store_true", help="rebuild videos that already exist")
    p.add_argument("--encoder", choices=["auto", *ENCODERS], default="auto", help="video encoder (default: auto, the first available of NVENC, Quick Sync and CPU)")
    p.add_argument("--guide", choices=GUIDE, default="low", help="level of the melody that doubles the singer (default: low)")
    p.add_argument("--cpus", type=int, default=4, help="logical CPUs to use, least powerful first (default: 4)")
    p.add_argument("--fast", action="store_true", help="use every CPU; do not run this during a live set")
    args = p.parse_args()

    sf2 = args.sf2 or find_soundfont()
    if not sf2 or not sf2.is_file():
        sys.exit("No .sf2 SoundFont found.")
    if not find_tool("fluidsynth") or not find_tool("ffmpeg"):
        sys.exit("FluidSynth and ffmpeg are required, in tools/ or on PATH.")
    cpus = limit_cpus(os.cpu_count() if args.fast else args.cpus)

    songs = []                                           # (file, destination folder)
    for s in args.sources:
        if s.is_dir():
            songs += [(f, args.output / f.parent.relative_to(s)) for f in sorted(s.rglob("*")) if f.suffix.lower() in MIDI_TYPES]
        else:
            songs.append((s, args.output))
    encoder = choose_encoder(args.encoder)
    log.info("video encoder: %s", encoder)
    errors = 0
    for f, folder in songs:
        output = find_video(f, folder)
        if is_ready(f, output) and not args.force:
            log.info("ready       %s", f.name)
            continue
        started = time.perf_counter()
        try:
            song = convert(f.resolve(), output.resolve(), sf2.resolve(), len(cpus), encoder, guide=args.guide)
            log.info("%5.1f s     %s  (%.0f s, %d lyric lines)", time.perf_counter() - started, f.name, song.duration, len(song.lines))
        except Exception as e:
            errors += 1
            log.error("ERROR       %s: %s", f.name, e)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
