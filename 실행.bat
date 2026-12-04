@echo off
chcp 65001 > nul
cd /d "%~dp0"
python hardsub_extractor.py
if errorlevel 1 pause
