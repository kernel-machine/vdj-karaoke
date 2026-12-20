@echo off
title VDJ Karaoke
cd /d "%~dp0"
echo Starting VDJ Karaoke...
python server.py --background --open
if errorlevel 1 pause
