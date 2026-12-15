@echo off
rem Local whisper-server for voice input (127.0.0.1:8178).
rem build-clang = clang build (about 5x faster than the old MSVC build in build\). Old file: startup-backup-20261106\start-server.msvc.cmd
rem Do not use -t 12 (all cores): it fights other apps and gets 5-10x slower.
rem Accuracy-first option: replace the -m path with %~dp0models\ggml-large-v3-turbo-q8_0.bin (3-5 s per input instead of about 1 s).
"%~dp0build-clang\bin\whisper-server.exe" -m "%APPDATA%\com.bradenwong.whispering\models\whisper\ggml-small-q8_0.bin" -l ja -t 8 --host 127.0.0.1 --port 8178 --inference-path /v1/audio/transcriptions > "%~dp0server.log" 2>&1
