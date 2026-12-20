# Notes for Claude

VDJ Karaoke lets VirtualDJ browse a MIDI/KAR library and load songs on a deck as karaoke
videos. It is meant for public release.

## Conventions

- Everything in the project is in English: code, messages, file names, docs. The author chats in Italian.
- It must run on other people's PCs: no assumptions about hardware, paths or a bundled SoundFont.
- Live use comes first: keep CPU use low while VirtualDJ plays, and let a deck request go ahead of batch work.
- Python standard library only. Python costs 0.2% of the conversion CPU time; the rest is ffmpeg and FluidSynth.
- Never commit songs, videos, SoundFonts or `tools/`.

## State on 2026-12-20

- Done and tried with real songs: `convert.py`, `server.py`, `web/index.html`.
- `plugin/VdjKaraoke.cpp` is written but **has never been compiled or loaded in VirtualDJ**.
- `tests/test_plugin.py` loads the built DLL through its virtual tables, as VirtualDJ does. It is skipped
  until the DLL exists and has never run either, so a failure may be in the test itself.

## Next steps

1. `.\setup.ps1`, then `.\plugin\build.ps1` and `python -m unittest discover tests` with the service stopped (the plugin test needs port 8766).
2. `.\plugin\build.ps1 -Install`, restart VirtualDJ and look under Online Music for "VDJ Karaoke".
3. Check in VirtualDJ: browsing, search, context menus, loading a ready and an unconverted song, seeking, video output,
   and the effect of `isKaraoke` (the last field sent by `tracks()` in `server.py`; no rebuild needed to change it).
4. Play two video decks with stems while converting, with NVENC and with the CPU, and listen for dropouts.
5. Before release: a "Browse" button for folders, a package that includes Python, a project licence, the terms of the
   VirtualDJ SDK headers in `plugin/sdk`, ffmpeg (GPL) and FluidSynth (LGPL) distribution, and AMD's AMF encoder.

## Findings worth keeping

- The plugin needs the Microsoft C++ ABI: MinGW lays out the SDK's virtual destructor differently.
- ffmpeg's default AAC coder took longer than the whole video; `-aac_coder fast` fixed it.
- Quick Sync saved little CPU on an i7-13700H (7-20%, against 36-56% with NVENC).
- Drawing text on the GPU with libplacebo was not clearly faster than libass on the CPU.
