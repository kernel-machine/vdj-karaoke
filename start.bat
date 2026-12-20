@echo off
title VDJ Karaoke
cd /d "%~dp0"
rem The release package brings its own Python.
set "PYTHON=python"
if exist "python\python.exe" set "PYTHON=python\python.exe"
echo Starting VDJ Karaoke...
"%PYTHON%" server.py --background --open
if errorlevel 1 pause
