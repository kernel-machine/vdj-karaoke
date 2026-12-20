# Downloads ffmpeg, FluidSynth and a basic SoundFont into tools/ if they are missing.
# Optional: start.bat downloads them too.
$ErrorActionPreference = 'Stop'

if (Get-Command python -ErrorAction SilentlyContinue) {
    Write-Output 'Python: ready'
    python (Join-Path $PSScriptRoot 'get_tools.py')
} else { Write-Output 'Python: MISSING. Install it with: winget install Python.Python.3.13, then run this again.' }
