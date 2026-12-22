# Notes for Claude

VDJ Karaoke lets VirtualDJ browse a MIDI/KAR library and load songs on a deck as karaoke
videos. It is meant for public release.

## Conventions

- Everything in the project is in English: code, messages, file names, docs. The author chats in Italian.
- It must run on other people's PCs: no assumptions about hardware, paths or a bundled SoundFont.
- Live use comes first: keep CPU use low while VirtualDJ plays, and let a deck request go ahead of batch work.
- Python standard library only. Python costs 0.2% of the conversion CPU time; the rest is ffmpeg and FluidSynth.
- `README.md` is for users; technical details go in `DEVELOPMENT.md`.
- Never commit songs, videos, SoundFonts or `tools/`.

## State on 2026-12-20

- Done and tried with real songs: `convert.py`, `server.py`, `web/index.html`.
- `plugin/VdjKaraoke.cpp` compiles with MSVC 19.44 and passes its tests. VirtualDJ Pro loads it and lists the folders;
  the rest of step 3 is not confirmed yet.
- `tests/test_plugin.py` loads the built DLL through its virtual tables, as VirtualDJ does. It is skipped
  until the DLL exists.

## Next steps

1. `.\setup.ps1`, then `.\plugin\build.ps1` and `python -m unittest discover tests` with the service stopped (the plugin test needs port 8766).
2. `.\plugin\build.ps1 -Install`, restart VirtualDJ and look under Online Music for "VDJ Karaoke".
3. Check in VirtualDJ: browsing, search, context menus, loading a ready and an unconverted song, seeking, video output,
   and the effect of `isKaraoke` (the last field sent by `tracks()` in `server.py`; no rebuild needed to change it).
4. Play two video decks with stems while converting, with NVENC and with the CPU, and listen for dropouts.
5. Before release: ask Atomix whether the SDK headers in `plugin/sdk` may be redistributed (their public pages and EULA
   do not say), and try AMD's AMF encoder.

## Findings worth keeping

- Online Source plugins need a VirtualDJ Pro licence (VDJPedia, Plugins_SDKv8_Example7). Without it, build 9746 did not
  load the installed DLL and "VDJ Karaoke" did not appear.
- Licence: GPLv3 only, with a section 7 permission for VirtualDJ and its SDK, which are not free software. The package
  carries the source of the plugin but not the SDK headers.
- `package.py` builds the zip for users with the embeddable Python: no tkinter, and only `python313._pth` sets the
  module path. Python checks HTTPS against the root certificates already in Windows, so test the downloads on a new PC.
- `start.bat` runs the service without a window; its start-up errors go to `data/start.log`. The service copies the
  plugin into VirtualDJ on every start if it is missing or different.
- VirtualDJ's search bar works with "VDJ Karaoke" itself selected, not with one of its subfolders (tried by the user on Pro).
  `OnSearch` receives only the text, not the folder.
- The user saw "Not converted" stay in VirtualDJ after a conversion. The SDK cannot update a listed track, so the comment
  now holds only fixed facts.
- Guide melody: found by comparing each channel with the syllables while someone sings (444 of 500 songs sampled from the
  author's 10,273; nearly always channel 4). When in doubt the song stays as it is. "Low" synthesizes it apart and puts it
  15 LU under the music: in four files it was from 11 LU under to 7 LU over. It adds 1-2.5 s to a conversion.
- VirtualDJ Pro (2026-12) loads a video with one plain GET, without ranges, and shows "Downloading N%" from the bytes
  received against Content-Length. `live.py` uses that to show the conversion; a connection closed early is the only way
  to report a failure there, so a song that failed before is answered the old way, with the reason.
- Playing a song while it is still being converted: the author decided against it. VirtualDJ starts a cloud video early if its index comes first
  (their CloudDrive FAQ; not tried with a plugin), but ours is known only at the end, and the loudness needs the whole song. It would save
  about 2.5 s of 6.5 for Sandra.mid (an estimate), and a conversion that fails would stop the music in front of the audience.
- The plugin needs the Microsoft C++ ABI: MinGW lays out the SDK's virtual destructor differently.
- `get_tools.py` pins the SHA-256 of ffmpeg, FluidSynth and the basic SoundFont, MuseScore General (MIT).
  GeneralUser GS was left out: its author asks not to link to the file directly. They are downloaded from their publishers, not
  redistributed; an ffmpeg already on PATH is used only if it has what a conversion needs
  (`FFMPEG_NEEDS`): other programs leave old or reduced ones there.
- libass draws and blends all the text again on every frame, even when nothing moves: the lines that were still took half the
  time. `build_ass` therefore makes two files: `still.ass` is drawn only on the frames where it changes, and `sung.ass` has
  just the colours of the line being sung. Making the frames is about 4 times faster, and they look the same.
- An image input has a time base of 1/25: without `settb` the colours advanced at 25 frames per second in a 30 fps video.
- ffmpeg 9.1 refuses an expression with more than about 100 terms added in a row ("Cannot allocate memory"): add them in pairs.
- With fast video, FluidSynth is what a conversion waits for, and its `synth.cpu-cores` hardly helps. `split_notes` shares the
  notes of every channel among several FluidSynths. Channels with drums, mono, legato or portamento stay whole.
  `MAX_SYNTHS` is 1 all the same, to save memory: see the i7-13700H below. The measurements before that decision used 4.
- Measured on a Ryzen 9 3900XT with an RTX 3060 Ti (2026-12-22; Sandra.mid, 209 s, a 2 GB SoundFont on another drive, `--cpus 10`,
  medians of 3). This Ryzen has no E-cores; the i7-13700H is below:
  - With the SoundFont in the Windows file cache NVENC itself was the limit: 1 to 4 jobs took the same 7.2 s and 6-8 were slower.
    Preset p3 instead of p4 took 5.6 s, with the same SSIM and size (total 7.4-7.5 to 6.2-6.6 s). p1 and p2 made files 16% larger
    and saved nothing more, because the sound then ends last.
  - The first conversion after the SoundFont leaves the cache took 10.6 s with either preset: FluidSynth waits 5 s for the drive.
  - `MAX_SYNTHS` 1/2/4/8 finished the synthesis in 4.4/3.5/3.3/3.9 s; 8 used twice the CPU time of 4.
  - `--cpus` 4/8/10/20 with NVENC p4: 10.7/7.6/7.4/7.6 s. The CPU encoder with 4/10/20: 18.8/10.7/9.2 s and 3-5 times the CPU time.
  - Normal priority changed nothing on an idle computer. Writing the temporary WAV files cost at most 0.4 s, antivirus included.
  - 10 CPUs are 5 cores with both their threads. One thread on each of 10 cores saved 0.6 s, but would leave VirtualDJ only
    2 free cores: not done.
- Measured on a Dell XPS 15 9530, i7-13700H with an RTX 4050 Laptop (2026-12-22; same song and SoundFont size, on the NVMe SSD, `--cpus 10`,
  Balanced plan, ffmpeg 8.0, medians of 3):
  - Battery was why a conversion took 26-37 s. `main` with Quick Sync: 11.4 s on mains, 27.7 s on battery (32-37 s from the service),
    where Windows uses the "best power efficiency" mode and the CPU ran at about 60% of its base speed instead of 140%.
  - On battery Windows also slows down processes of low priority (EcoQoS). `keep_speed` opts the tools out: 20.5 to 15.6 s with NVENC,
    with the same priority and CPUs. It gained nothing with Quick Sync (22-23 s). Some minutes after unplugging it got worse: the first
    conversions took 16 s without it. Normal priority gave 19.8 s against 22.1. On mains `keep_speed`
    changes nothing (6.6 and 6.8 s), and the author plays on mains.
  - On mains: NVENC 9.3 s on `main` and 6.9 s with this branch; Quick Sync 11.4 and 11.8 s, because the video is the limit there.
    With NVENC the AAC encoder ends last: it has one thread, 2.0 s on a P-core and 3.6 s on an E-core. Pinning it to the P-core gained nothing.
  - 10 CPUs are the 8 E-cores and both threads of one P-core. Only E-cores 9.2 s, 10 threads of P-cores 5.8 s: it would take them from
    VirtualDJ, so not done. `--cpus` 4/8/10/20: 10.7/9.0/7.0/5.5 s.
  - `MAX_SYNTHS` 1/2/4/8: 7.4/6.9/6.8/7.9 s. `MAX_HARDWARE_JOBS` 1/2/4: 8.3/7.0/6.8 s. p3 and p4: 6.8 and 7.0 s. CPU encoder: 10.2 s.
  - Every FluidSynth loads the instruments again. NVENC, whole conversion: `main` 8.8 s, 33 CPU seconds and 1.8 GB more memory in use at the
    peak; this branch with `MAX_SYNTHS` 1: 7.3 s, 20 and 1.8 GB; 2: 6.8 s, 22 and 2.3 GB; 4: 6.8 s, 26 and 3.3 GB. So it is 1. With it the
    sound differs from that of `main` by as much as two conversions of `main` do (38 dB below the music), with the same loudness and peak.
  - Neither normal priority (6.8 s) nor a SoundFont out of the file cache made a difference on mains.
  - Quick Sync with `-preset veryfast`: 11.8 to 10.5 s on mains, nothing on battery, SSIM 0.9998, files 1% larger. Not done.
  - NVENC against Quick Sync, whole conversion with AAC: 6.7 and 11.9 s, 26 and 41 CPU seconds (video alone 10 and 21), 3.3 and 3.1 GB more
    memory in use at the peak, 2.4 GB of it FluidSynth. NVENC also takes 450 MB on the graphics card. Video of 10.2 and 5.7 MB, SSIM 0.9995
    and 0.9984. The CPU ran at 140% of its base speed with Quick Sync and 165% with NVENC: the integrated GPU probably shares its power.
  - Audio codecs, decided by the author: AAC stays as it is. FLAC takes 0.6 s instead of 2.6-3.5 s (4.9 s in all with NVENC p1), but each
    video is 15 MB larger. AAC in 4 parallel pieces saved 1 s (7.0 to 6.0 s) with the same size, sync and signal-to-noise ratio (33.3 and
    33.4 dB): refused, to take no risk with the sound. AC-3 448k is as quick as FLAC and 5 MB larger than AAC; not tried in VirtualDJ.
    None of ffmpeg's audio encoders tried has threads.
  - NVENC p3 with `-cq 28` instead of 23 would make the video about 25% smaller (SSIM 0.9992 against 0.9995): not done.
  - Drawing the frames takes only 1.9 s: NVENC is the limit of the video. After a pause of some seconds p3 took about 1 s more than p1.
    HEVC p1 saved 0.2 s more in all, lossless H.264 0.1 s with larger files. No B-frames, AV1 and the CPU codecs were not better.
  - After some minutes of continuous conversions the CPU fell to its base speed (7-9 s instead of 5-7): pause between measurements.
- Faster x264 presets saved at most 10% of the encoding time and often made larger files.
- ffmpeg's default AAC coder took longer than the whole video; `-aac_coder fast` fixed it.
- `auto` tries NVENC, Quick Sync and the CPU in this order. Quick Sync was left out while drawing the text took most of the CPU time (it
  saved 7-20% on an i7-13700H). Since `still.ass` it saves 40%: 40 CPU seconds against 68 for Sandra.mid, 12.0 s against 9.6. Not tried on
  a computer without NVIDIA, where VirtualDJ would use the same Intel graphics.
- Drawing text on the GPU with libplacebo was not clearly faster than libass on the CPU.
