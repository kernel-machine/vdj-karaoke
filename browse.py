"""Let the user choose a folder or a SoundFont in the Windows dialog, and print the choice.

Usage:  python browse.py library|videos|soundfont [current path]

server.py runs it as a separate process, because a window needs a main thread of its own.
It calls Windows directly: the Python in the release package has no tkinter.
"""
import ctypes as c
import sys
import uuid
from pathlib import Path

TITLES = {"library": "Choose the song folder", "videos": "Choose the video folder", "soundfont": "Choose a SoundFont"}
PICK_FOLDERS, REAL_FILES, MUST_EXIST = 0x20, 0x40, 0x800 | 0x1000
FILE_PATH = 0x80058000                  # SIGDN_FILESYSPATH
CANCELLED = 0x800704C7
# Positions in the virtual tables of IFileOpenDialog and IShellItem.
RELEASE, SHOW, SET_FILE_TYPES, SET_OPTIONS, GET_OPTIONS, SET_FOLDER, SET_FILE_NAME, SET_TITLE, GET_RESULT = 2, 3, 4, 9, 10, 12, 15, 17, 20
GET_DISPLAY_NAME = 5


class FileType(c.Structure):
    _fields_ = [("name", c.c_wchar_p), ("pattern", c.c_wchar_p)]


def guid(text):
    return c.create_string_buffer(uuid.UUID(text).bytes_le, 16)


def call(this, slot, *args, types=()):
    """Call a COM method; raise OSError if it fails."""
    table = c.cast(this, c.POINTER(c.POINTER(c.c_void_p))).contents
    c.WINFUNCTYPE(c.HRESULT, c.c_void_p, *types)(table[slot])(this, *args)


def choose(kind, current=""):
    """Return the chosen path, or "" if the window was closed."""
    c.windll.shcore.SetProcessDpiAwareness(1)               # sharp text on scaled screens
    ole32, shell32, user32 = c.OleDLL("ole32"), c.OleDLL("shell32"), c.windll.user32
    ole32.CoInitializeEx(None, 2)
    dialog = c.c_void_p()
    ole32.CoCreateInstance(guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"), None, 1, guid("D57C7288-D4AD-4768-BE02-9D969532D960"), c.byref(dialog))
    options = c.c_uint()
    call(dialog, GET_OPTIONS, c.byref(options), types=[c.c_void_p])
    wanted = options.value | REAL_FILES | MUST_EXIST | (0 if kind == "soundfont" else PICK_FOLDERS)
    call(dialog, SET_OPTIONS, wanted, types=[c.c_uint])
    call(dialog, SET_TITLE, TITLES[kind], types=[c.c_wchar_p])
    if kind == "soundfont":
        call(dialog, SET_FILE_TYPES, 1, c.byref(FileType("SoundFont (*.sf2, *.sf3)", "*.sf2;*.sf3")), types=[c.c_uint, c.c_void_p])
    start = Path(current)
    if current and start.is_file():
        call(dialog, SET_FILE_NAME, start.name, types=[c.c_wchar_p])
    if current and not start.is_dir():
        start = start.parent
    if current and start.is_absolute() and start.is_dir():
        folder = c.c_void_p()
        shell32.SHCreateItemFromParsingName(c.c_wchar_p(str(start)), None, guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), c.byref(folder))
        call(dialog, SET_FOLDER, folder, types=[c.c_void_p])
    # An invisible owner that stays on top, or the dialog could open behind the browser.
    user32.CreateWindowExW.restype = c.c_void_p
    owner = user32.CreateWindowExW(0x8, "Static", None, 0x80000000, 0, 0, 0, 0, None, None, None, None)
    user32.SetForegroundWindow(c.c_void_p(owner))
    try:
        call(dialog, SHOW, owner, types=[c.c_void_p])
    except OSError as e:
        if e.winerror & 0xFFFFFFFF == CANCELLED:
            return ""
        raise
    item, path = c.c_void_p(), c.c_wchar_p()
    call(dialog, GET_RESULT, c.byref(item), types=[c.c_void_p])
    call(item, GET_DISPLAY_NAME, FILE_PATH, c.byref(path), types=[c.c_uint, c.c_void_p])
    return path.value


if __name__ == "__main__":
    sys.stdout.buffer.write(choose(*sys.argv[1:]).encode("utf-8"))
