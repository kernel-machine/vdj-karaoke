# Builds the VirtualDJ plugin with the Microsoft C++ compiler.
#   .\plugin\build.ps1            build only
#   .\plugin\build.ps1 -Install   build and copy it to VirtualDJ
param([switch]$Install)
$ErrorActionPreference = 'Stop'

# server.py holds the version of the whole project.
$found = Select-String -Path (Join-Path $PSScriptRoot '..\server.py') -Pattern '^VERSION = "([\d.]+)"'
if (-not $found) { throw 'VERSION was not found in server.py.' }
$Version = $found.Matches[0].Groups[1].Value

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) { throw 'Microsoft C++ Build Tools are not installed.' }
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'The C++ workload of the Microsoft Build Tools is not installed.' }

$out = Join-Path $PSScriptRoot 'build'
New-Item -ItemType Directory -Force $out | Out-Null
$dll = Join-Path $out 'VDJ Karaoke.dll'
$command = "call `"$vs\VC\Auxiliary\Build\vcvars64.bat`" >nul && cd /d `"$PSScriptRoot`" && " +
    "cl /nologo /LD /O2 /MT /std:c++17 /EHsc /utf-8 /W4 /WX /wd4100 /DUNICODE /DNDEBUG /DPLUGIN_VERSION=\`"$Version\`" " +
    "VdjKaraoke.cpp /Fo`"build\\`" /Fe`"build\VDJ Karaoke.dll`" /link winhttp.lib"
$script = Join-Path $out 'compile.cmd'
Set-Content -Path $script -Value "@echo off`r`n$command" -Encoding oem
& cmd.exe /d /c "`"$script`""
if ($LASTEXITCODE) { throw "The compiler failed with exit code $LASTEXITCODE." }
Write-Output "Built $dll"

if ($Install) {
    $target = Join-Path $env:LOCALAPPDATA 'VirtualDJ\Plugins64\OnlineSources'
    if (-not (Test-Path (Split-Path (Split-Path $target)))) { throw 'VirtualDJ was not found for this Windows user.' }
    New-Item -ItemType Directory -Force $target | Out-Null
    Copy-Item $dll $target -Force
    Write-Output "Installed in $target. Restart VirtualDJ."
}
