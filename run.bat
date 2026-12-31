@echo off
setlocal
cd /d "%~dp0"

py -3 scripts\compose_up.py --build %*
