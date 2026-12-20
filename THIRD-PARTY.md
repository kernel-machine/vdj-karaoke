# Third-party notices

## VDJ Companion (vdj-stream)

The way the plugin talks to a local service follows
<https://github.com/rcsy-px/vdj-stream>, and parts of the plugin derive from it.

```text
MIT License

Copyright (c) 2026 rcsy-px

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## VirtualDJ plugin SDK

`plugin/sdk` contains header files of the VirtualDJ plugin SDK, (c) Atomix Productions.
They are not covered by this project's licence. This project is not affiliated with Atomix Productions.

## Python

The release package includes the unmodified embeddable Python from <https://www.python.org/>, under the PSF licence.
Its terms, and those of the libraries inside it, are in `python/LICENSE.txt`.

## Downloaded on the first start

These are not part of this project or its package. The service downloads them from their publishers and runs the
programs as separate processes.

- ffmpeg, GPL version 3 build: <https://www.gyan.dev/ffmpeg/builds/>
- FluidSynth, LGPL version 2.1 or later: <https://www.fluidsynth.org/>
- MuseScore General SoundFont, MIT licence. Copyright (c) 2000-2002, 2008 Frank Wen, 2014-17 Michael Cowgill,
  2018-20 S. Christian Collins. Full licence and credits:
  <https://ftp.osuosl.org/pub/musescore/soundfont/MuseScore_General/MuseScore_General_License.md>
