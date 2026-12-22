# Development

How VDJ Karaoke works and how to build it. For installation and use, see [README.md](README.md).

## Run from source

Requires Windows and Python 3.12 or later. There are no Python packages to install.

1. Optional: run `.\setup.ps1` in PowerShell to download ffmpeg, FluidSynth and the basic SoundFont into `tools/`.
   `start.bat` downloads them too. If Windows blocks the script: `powershell -ExecutionPolicy Bypass -File setup.ps1`
2. Run `start.bat`, or `python server.py` to keep the service in the window.

A FluidSynth already on `PATH` is used as it is; an ffmpeg only if it has the features that a conversion needs. A SoundFont in the project folder comes before the basic one,
and the one chosen in the control panel comes before both.

## Build the plugin

You need the Microsoft C++ Build Tools ("Desktop development with C++"). MinGW does not work: it lays out the SDK's
virtual destructor differently.

```powershell
.\plugin\build.ps1
```

`start.bat` copies the plugin into VirtualDJ when it is missing or different. Close VirtualDJ before an update.

## Test

```powershell
python -m unittest discover tests
```

Stop the service first: the plugin test needs port 8766. It is skipped until the plugin is built.

## Build the package

```powershell
python package.py
```

This writes `dist/VDJ-Karaoke-VERSION.zip`, with Python included. The version is `VERSION` in `server.py`; after
changing it, build the plugin again first.

## Release

1. Change `VERSION` in `server.py` and push to `main`.
2. GitHub Actions builds the plugin, runs the tests and creates a draft release with the zip. If that version is already
   released, it does nothing. While the release is still a draft, each push to `main` replaces its zip and keeps its notes.
3. Check the draft on the Releases page, edit the notes and publish it.

## How it works

| File | Role |
| --- | --- |
| `convert.py` | Reads lyrics and timing, synthesizes the audio and renders the video |
| `server.py` | Local service: song index, queue, settings, video streaming |
| `web/index.html` | Control panel. It looks like a karaoke screen: yellow means done. One file, only fonts that Windows has, no animations |
| `live.py` | Sends a video to a deck while it is being converted, so that VirtualDJ shows a percentage |
| `get_tools.py` | Downloads ffmpeg, FluidSynth and a basic SoundFont when they are missing |
| `package.py` | Builds the zip for users, with Python included, in `dist/` |
| `browse.py` | Opens the Windows dialog behind the "Browse" buttons |
| `plugin/` | VirtualDJ plugin, build script and SDK headers |
| `data/` | Settings, song index and log; created on first run |

The service only listens on `127.0.0.1` and refuses requests from other web sites. The
plugin uses these plain-text routes (tab-separated fields, one item per line):

- `/api/vdj/folders`: id, name
- `/api/vdj/folder/ID` and `/api/vdj/search?q=TEXT`: id, title, artist, seconds, comment, video (1/0), karaoke (1/0)
- `/api/vdj/stream/ID`: converts the song if needed and returns the address of the video: `/media/ID/NAME` when it is
  ready, `/live/ID/NAME` while it is being converted

VirtualDJ gives the plugin no way to update a song it has already listed, so the comment must not contain anything that
changes, such as whether the song is converted.

## Command line

```powershell
python convert.py "C:\Karaoke"
```

Name files `Artist - Title.mid` to get the right title screen. Videos are written to `Karaoke Videos`. Songs that are already converted are skipped.

| Option | Effect |
| --- | --- |
| `--encoder NAME` | `auto` (default: the first that works of NVENC, Quick Sync and the CPU), `nvenc`, `quicksync` or `cpu`. Falls back to the CPU when the hardware is missing or fails |
| `--cpus N` | Logical CPUs to use, least powerful first (default: 4) |
| `--fast` | Use every CPU. Quicker, but do not run it during a live set |
| `--guide LEVEL` | `normal`, `low` (default) or `off`: the melody that doubles the singer, when it is recognised |
| `--force` | Rebuild existing videos, for example after changing the SoundFont |
| `--sf2 FILE` | Use a specific SoundFont |
| `--output FOLDER` | Write videos somewhere else |

## CPU usage

By default the converter and the tools it starts are confined to 4 logical CPUs and run at low priority. On Intel hybrid
processors these are the efficiency cores, which leaves the performance cores to VirtualDJ.

One song is converted at a time. A song requested by a deck pauses the batch and goes first.

## Status

Working: converter, local service and control panel. The VirtualDJ plugin loads and lists the song folders. Seeking,
the context menus and converting while VirtualDJ plays have not been confirmed yet.
