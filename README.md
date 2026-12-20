# VDJ Karaoke

Use your MIDI/KAR songs as karaoke videos in VirtualDJ. VDJ Karaoke turns each song into an MP4 with the music and the
lyrics in time. You can browse your library in VirtualDJ, and a song that is not converted yet is converted when you
load it.

## What you need

- 64-bit Windows 10 or 11.
- Your own MIDI (`.mid`) or KAR (`.kar`) songs. No songs are included.
- An internet connection the first time, to download about 165 MB.
- VirtualDJ. To browse the songs inside VirtualDJ you need a **Pro** licence. [Without Pro](#without-virtualdj-pro)
  you can still convert the songs and play the videos.

## Install

1. Download `VDJ-Karaoke-VERSION.zip` from the [Releases](../../releases) page and extract the whole folder, for example
   to Documents. Do not run it from inside the zip.
2. Open `start.bat`. The control panel opens in your browser. The first time, wait until the downloads finish:
   ffmpeg, FluidSynth and a basic SoundFont.
3. In **Settings**, choose your song folder and the folder for the videos, then press **Save settings**.
4. Restart VirtualDJ. "VDJ Karaoke" is under **Online Music**.

Open `start.bat` again each time you want to use it. Its window closes by itself and the service keeps running.
To stop it, press **Stop service** in the control panel or open `stop.bat`.

## Get better sound

A SoundFont contains the instruments that play your MIDI files, so it decides how the songs sound. The basic one is
MuseScore General. If you have a better General MIDI SoundFont (`.sf2` or `.sf3`), choose it in **Settings** before you
convert your library: videos that are ready keep the old sound until you rebuild them.

## Name your songs

Name the files `Artist - Title.mid` to get the right artist and title in the list and on the title screen.
`Artist--Title.mid` works too.

If your songs are in one folder for each artist instead, such as `Battisti/Il-mio-canto-libero.mid`, set **Artist** to
**File name or folder** in the settings: the song becomes "Il mio canto libero" by "Battisti". Hyphens and underscores
between the words of a title are always shown as spaces.

## Use it in VirtualDJ

- **All songs** lists your library, **Ready to play** lists the songs already converted, and your own folders follow.
- To search, select **VDJ Karaoke** itself under **Online Music**, then type in the search bar. It finds titles, artists
  and folder names in the whole library. The search does not work while one of the folders inside it is selected.
- Load a song on a deck. If it is not converted yet, it is converted now, usually in less than half a minute.
  VirtualDJ shows "Downloading" with a percentage, which is an estimate of how far the conversion is.
- Right-click a song to convert it now, rebuild its video or stop the conversion. Right-click a folder to convert all of it.
- The comment says whether the song has lyrics. To see which songs are converted, open **Ready to play**.

**Before a live set, convert your songs in advance** with **Convert all songs** in the control panel.

## Without VirtualDJ Pro

Convert the songs in the control panel, then open your video folder in VirtualDJ's browser and play the videos like any
other file.

## Settings

| Setting | What it does |
| --- | --- |
| Song folder | Your MIDI/KAR files. Subfolders are included |
| Video folder | Where the videos are saved |
| SoundFont | The instruments used to play the songs |
| Guide melody | Level of the instrument that plays the singer's part: **Normal**, **Low** (default) or **Off**. Only songs where it is clearly recognised change. Videos that are ready keep the old level until you rebuild them |
| Artist | Where the artist comes from when the file is not named `Artist - Title`: nowhere (default) or its folder. Videos that are ready keep the old title screen until you rebuild them |
| Video encoder | Leave it on Automatic. It uses the graphics card when it can, otherwise the CPU |
| CPU limit | How much of the processor a conversion may use. Keep it low while you play |

## Free some space

A video takes about 4 MB per minute. **Videos** in the control panel shows the space used, and **Delete all videos…**
frees it. This deletes for good, but only videos made by this program: your songs and other videos are not touched.

## Update

Open `stop.bat`, close VirtualDJ and extract the new version over the old one. Your settings are kept. Then open
`start.bat`, which also updates the plugin in VirtualDJ.

## If something goes wrong

| Problem | What to do |
| --- | --- |
| Windows warns about `start.bat` | The file is not signed. If you downloaded it from this project, choose **More info**, then **Run anyway** |
| "VDJ Karaoke" is not in VirtualDJ | Check that you have VirtualDJ Pro, open `start.bat`, then restart VirtualDJ |
| VirtualDJ shows "Not running: open start.bat" | The service is stopped. Open `start.bat` |
| The control panel says "Not ready yet" | The top of the page says what is missing, such as a folder that is not set |
| The search bar finds nothing | Select **VDJ Karaoke** itself, not one of its folders, and search again |
| A download fails | Check the internet connection, then open `stop.bat` and `start.bat` |
| A song fails to convert | Search for it in the control panel to read the reason. Often the file is damaged or is not a real MIDI file |
| The melody over the singer is too loud | Set **Guide melody** to Low or Off and rebuild the video |
| A video has the old sound | Rebuild it: right-click the song in VirtualDJ, or search for it in the control panel |

The full messages are in `data/server.log` and `data/start.log`.

## Privacy

The service runs only on your computer and cannot be reached from other devices. It goes online only to download the
programs it needs.

## For developers

See [DEVELOPMENT.md](DEVELOPMENT.md) for the command line, the source code and how to build the plugin.

## Licence

Copyright (C) 2026 Luca Giovannesi

VDJ Karaoke is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
License, version 3, as published by the Free Software Foundation. It comes without any warranty. See [LICENSE](LICENSE).

Additional permission under section 7 of the GNU GPL version 3: you may combine the plugin with the VirtualDJ plugin
SDK and with VirtualDJ, or a modified version of either, and convey the resulting work. The source code you must
provide does not include the source code of VirtualDJ or of its SDK.

The licence does not cover the files in `plugin/sdk`, which belong to Atomix Productions.
See [THIRD-PARTY.md](THIRD-PARTY.md) for these and the other third-party parts.
