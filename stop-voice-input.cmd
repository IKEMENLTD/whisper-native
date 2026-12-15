@echo off
chcp 65001 >nul
rem 音声入力を全部止める（見張り役 → Whispering → whisper-server の順）。また動かすときは start-voice-input.vbs
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | Where-Object CommandLine -match 'voice-input-keeper|ptt_win_h' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Get-Process whispering,whisper-server,asr-worker -ErrorAction SilentlyContinue | Stop-Process -Force"
echo 音声入力を止めました。また使うときは start-voice-input.vbs をダブルクリックしてください。
pause
