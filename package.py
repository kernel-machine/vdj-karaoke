"""Build the package for users: dist/VDJ-Karaoke-VERSION.zip, with Python included.

Usage:  .\\plugin\\build.ps1; python package.py

ffmpeg, FluidSynth and the basic SoundFont are not inside: the service downloads them on the first start.
"""
import hashlib
import io
import sys
import urllib.request
import zipfile

import convert as conv
import server

PYTHON_URL = "https://www.python.org/ftp/python/3.13.14/python-3.13.14-embed-amd64.zip"
PYTHON_SHA256 = "90b4e5b9898b72d744650524bff92377c367f44bd5fbd09e3148656c080ad907"
FILES = ["start.bat", "stop.bat", "server.py", "convert.py", "browse.py", "get_tools.py", "live.py", "web/index.html", "plugin/build/VDJ Karaoke.dll", "README.md", "DEVELOPMENT.md", "LICENSE", "THIRD-PARTY.md",
         "plugin/VdjKaraoke.cpp", "plugin/build.ps1", "setup.ps1", "package.py"]      # the GPL asks for the source of the DLL too
README = """VDJ Karaoke {version}
Plays your MIDI/KAR files as karaoke videos in VirtualDJ. Needs 64-bit Windows 10 or 11.

1. Extract the whole folder, for example to Documents. Do not run it from inside the zip.
2. Open start.bat. The control panel opens in your browser.
   The first time it downloads ffmpeg, FluidSynth and a basic SoundFont (about 165 MB).
3. In Settings choose your song folder, and a better SoundFont if you have one. Press "Save settings".
4. Restart VirtualDJ and look for "VDJ Karaoke" under Online Music. This needs VirtualDJ Pro.
   Without Pro, convert the songs in the control panel and open the "Karaoke Videos" folder in VirtualDJ.

To stop the service press "Stop service" in the control panel, or open stop.bat.
To update, open stop.bat, close VirtualDJ and extract the new version over the old one. Your settings are kept.

Free software under the GNU GPL version 3, without any warranty. See LICENSE, README.md and THIRD-PARTY.md.
The source code is in this folder. The VirtualDJ SDK headers, needed to rebuild the plugin, come from
https://www.virtualdj.com/wiki/Developers.html
"""


def main():
    missing = [f for f in FILES if not (conv.BASE / f).is_file()]
    if missing:
        sys.exit("Missing: " + ", ".join(missing) + ". Build the plugin first with .\\plugin\\build.ps1")
    with urllib.request.urlopen(PYTHON_URL, timeout=30) as r:
        python = r.read()
    if hashlib.sha256(python).hexdigest() != PYTHON_SHA256:
        sys.exit("The Python download is damaged or was changed.")
    target = conv.BASE / "dist" / f"VDJ-Karaoke-{server.VERSION}.zip"
    target.parent.mkdir(exist_ok=True)
    top = "VDJ Karaoke/"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in FILES:
            z.write(conv.BASE / f, top + f)
        z.writestr(top + "READ ME FIRST.txt", README.format(version=server.VERSION).replace("\n", "\r\n"))
        with zipfile.ZipFile(io.BytesIO(python)) as source:
            for name in source.namelist():
                data = source.read(name)
                if name.endswith("._pth"):       # this file alone decides where Python looks for modules
                    data += b"\r\n..\r\n"
                z.writestr(f"{top}python/{name}", data)
    print(f"{target} ({target.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
