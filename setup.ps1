# Downloads FluidSynth into tools/ and reports what else is missing.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$url = 'https://github.com/FluidSynth/fluidsynth/releases/download/v2.6.4/fluidsynth-v2.6.4-win10-x64-cpp11.zip'
$sha256 = 'c61d0a5df1228b67efed6d7265ca51075153f6d7edb5d38bbb5fc4b806282ac4'
$target = Join-Path $PSScriptRoot 'tools\fluidsynth'

if (Get-ChildItem $target -Recurse -Filter fluidsynth.exe -ErrorAction SilentlyContinue) {
    Write-Output 'FluidSynth: ready'
} else {
    $zip = Join-Path ([IO.Path]::GetTempPath()) ('fluidsynth-' + [guid]::NewGuid() + '.zip')
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest $url -OutFile $zip -UseBasicParsing
        if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne $sha256) { throw 'The FluidSynth download is damaged or was changed.' }
        Expand-Archive $zip $target -Force
    } finally {
        if (Test-Path $zip) { Remove-Item $zip }
    }
    Write-Output 'FluidSynth: installed'
}

if (Get-Command ffmpeg -ErrorAction SilentlyContinue) { Write-Output 'ffmpeg: ready' }
else { Write-Output 'ffmpeg: MISSING. Install it with: winget install Gyan.FFmpeg' }
if (Get-Command python -ErrorAction SilentlyContinue) { Write-Output 'Python: ready' }
else { Write-Output 'Python: MISSING. Install it with: winget install Python.Python.3.13' }
if (Get-ChildItem $PSScriptRoot -Filter *.sf2) { Write-Output 'SoundFont: ready' }
else { Write-Output 'SoundFont: MISSING. Copy a General MIDI .sf2 file into this folder, or choose one in the control panel.' }
