"""Let the user choose a folder or a SoundFont in the Windows dialog, and print the choice.

Usage:  python browse.py library|videos|soundfont [current path]

server.py runs it as a separate process, because a window needs a main thread of its own.
"""
import ctypes
import os
import sys
import tkinter
from pathlib import Path
from tkinter import filedialog

TITLES = {"library": "Choose the song folder", "videos": "Choose the video folder", "soundfont": "Choose a SoundFont"}


def main(kind, current=""):
    if os.name == "nt":
        ctypes.windll.shcore.SetProcessDpiAwareness(1)      # sharp text on scaled screens
    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)                       # or the dialog could open behind the browser
    start = Path(current) if current else None
    if start and not start.is_dir():
        start = start.parent
    options = {"parent": root, "title": TITLES[kind]}
    if start and start.is_absolute() and start.is_dir():
        options["initialdir"] = str(start)
    if kind == "soundfont":
        chosen = filedialog.askopenfilename(filetypes=[("SoundFont", "*.sf2 *.sf3")], **options)
    else:
        chosen = filedialog.askdirectory(**options)
    sys.stdout.buffer.write((os.path.normpath(chosen) if chosen else "").encode("utf-8"))


if __name__ == "__main__":
    main(*sys.argv[1:])
