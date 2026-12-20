"""Download ffmpeg, FluidSynth and a basic SoundFont into tools/ when they are missing. Used by server.py at start-up and by setup.ps1.

Usage:  python get_tools.py
"""
import hashlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import convert as conv


@dataclass(frozen=True)
class Tool:
    label: str
    url: str
    sha256: str
    only: tuple = ()             # file names to keep; empty: everything


TOOLS = {
    "ffmpeg": Tool("ffmpeg", "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
                   "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd", ("ffmpeg.exe", "LICENSE", "README.txt")),
    "fluidsynth": Tool("FluidSynth", "https://github.com/FluidSynth/fluidsynth/releases/download/v2.6.4/fluidsynth-v2.6.4-win10-x64-cpp11.zip",
                       "c61d0a5df1228b67efed6d7265ca51075153f6d7edb5d38bbb5fc4b806282ac4"),
    # MIT licence; only for users who have not chosen a SoundFont of their own.
    "soundfont": Tool("a basic SoundFont", "https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General.sf3",
                      "5b85b6c2c61d10b2b91cddd41efcce7b25cd31c8271d511c73afafbef20b6fa3"),
}
PROGRAMS = ("ffmpeg", "fluidsynth")


def clean(base=conv.BASE):
    """Remove what a download left behind when the computer or the service stopped in the middle of it."""
    for name in TOOLS:
        for folder in Path(base).glob(f".{name}-*"):
            shutil.rmtree(folder, ignore_errors=True)


def download(name, base=conv.BASE, progress=lambda percent: None, stopping=lambda: False):
    """Raise OSError or ValueError if it fails; nothing is left in tools/ in that case."""
    tool, base = TOOLS[name], Path(base)
    with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=base) as t:
        archive, digest, done = Path(t) / "download.zip", hashlib.sha256(), 0
        with urllib.request.urlopen(tool.url, timeout=30) as r, open(archive, "wb") as f:
            size = int(r.headers.get("Content-Length") or 0)
            while block := r.read(64 * 1024):
                if stopping():
                    raise OSError("the service was stopped")
                f.write(block)
                digest.update(block)
                done += len(block)
                if size:
                    progress(done * 100 // size)
        if digest.hexdigest() != tool.sha256:
            raise ValueError("the download is damaged or was changed")
        unpacked = Path(t) / "unpacked"
        if name in PROGRAMS:
            with zipfile.ZipFile(archive) as z:
                z.extractall(unpacked, [m for m in z.namelist() if not tool.only or m.rsplit("/", 1)[-1] in tool.only])
            if not next(unpacked.glob(f"**/{name}.exe"), None):
                raise ValueError(f"the download does not contain {name}.exe")
        else:
            unpacked.mkdir()
            archive.rename(unpacked / tool.url.rsplit("/", 1)[-1])
        # Moved only when complete, so that an interrupted download is never mistaken for a working copy.
        target = base / "tools" / name
        target.mkdir(parents=True, exist_ok=True)
        for item in unpacked.iterdir():
            if (target / item.name).is_dir():
                shutil.rmtree(target / item.name)       # an incomplete copy of this same version
            shutil.move(item, target / item.name)
    conv.find_tool.cache_clear()


if __name__ == "__main__":
    failed = False
    for name, tool in TOOLS.items():
        try:
            if conv.find_tool(name) if name in PROGRAMS else conv.find_soundfont():
                print(f"{tool.label}: ready")
            else:
                print(f"{tool.label}: downloading...", flush=True)
                download(name)
                print(f"{tool.label}: installed")
        except (OSError, ValueError) as e:
            failed = True
            print(f"{tool.label}: could not be downloaded: {e}")
    sys.exit(failed)
