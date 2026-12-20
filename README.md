# VDJ Karaoke

Converts MIDI/KAR backing tracks to karaoke MP4 videos that VirtualDJ can load on a deck.

## Setup

Requires Windows and Python 3.12 or later.

1. Run `.\setup.ps1` in PowerShell. If you do not have ffmpeg, FluidSynth and
   a SoundFont, it downloads them into `tools/`, and so does `start.bat` the first time (about 165 MB).
   If Windows blocks the script: `powershell -ExecutionPolicy Bypass -File setup.ps1`
2. For better sound, put your own General MIDI SoundFont (`.sf2`) in this folder or choose it in the control panel.
   Otherwise the basic one, MuseScore General, is used.

The VirtualDJ plugin needs a VirtualDJ **Pro** licence: VirtualDJ offers Online Source plugins to Pro users only.
Without it, convert the songs in the control panel and open the `Karaoke Videos` folder in VirtualDJ's browser.

To build the plugin you also need the Microsoft C++ Build Tools ("Desktop development with C++").
Run:

```powershell
.\plugin\build.ps1
```

`start.bat` then copies the plugin into VirtualDJ when it is missing or out of date. Close VirtualDJ before an update.

## Control panel

Run `start.bat`. It starts the local service and opens <http://127.0.0.1:8766/>, where you
choose the song folder, SoundFont, video encoder and CPU limit, and convert songs ahead of
a set. Its window closes once the service is running in the background. To stop the service, use
"Stop service" in the control panel or run `stop.bat`, also before you update these files.

One song is converted at a time. A song requested by a deck pauses the batch and goes first.

## Command line

```powershell
python convert.py "C:\Karaoke"
```

Name files `Artist - Title.mid` to get the right title screen. Videos are written to `Karaoke Videos`. Songs that are already converted are skipped.

| Option | Effect |
| --- | --- |
| `--encoder NAME` | `auto` (default), `nvenc`, `quicksync` or `cpu`. Falls back to the CPU when the hardware is missing or fails |
| `--cpus N` | Logical CPUs to use, least powerful first (default: 4) |
| `--fast` | Use every CPU. Quicker, but do not run it during a live set |
| `--force` | Rebuild existing videos, for example after changing the SoundFont |
| `--sf2 FILE` | Use a specific SoundFont |
| `--output FOLDER` | Write videos somewhere else |

## CPU usage

By default the converter and the tools it starts are confined to 4 logical CPUs and run
at low priority. On Intel hybrid processors these are the efficiency cores, which leaves
the performance cores to VirtualDJ. Prepare the set beforehand with `--fast` when possible.

## How it works

| File | Role |
| --- | --- |
| `convert.py` | Reads lyrics and timing, synthesizes the audio and renders the video |
| `server.py` | Local service: song index, queue, settings, video streaming |
| `web/index.html` | Control panel |
| `get_tools.py` | Downloads ffmpeg, FluidSynth and a basic SoundFont when they are missing |
| `browse.py` | Opens the Windows dialog behind the "Browse" buttons |
| `plugin/` | VirtualDJ plugin, build script and SDK headers |
| `data/` | Settings, song index and log; created on first run |

The service only listens on `127.0.0.1` and refuses requests from other web sites. The
plugin uses these plain-text routes (tab-separated fields, one item per line):

- `/api/vdj/folders`: id, name
- `/api/vdj/folder/ID` and `/api/vdj/search?q=TEXT`: id, title, artist, seconds, comment, video (1/0), karaoke (1/0)
- `/api/vdj/stream/ID`: converts the song if needed, then returns the address of the video

Run the tests with `python -m unittest discover tests`.

## Status

Working: converter, local service and control panel. The VirtualDJ plugin loads and
lists the song folders; loading songs on a deck has not been confirmed yet.

See [THIRD-PARTY.md](THIRD-PARTY.md) for third-party notices.
