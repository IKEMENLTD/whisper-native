<#
  Win＋H の音声入力を、この PC に入れる（ARM64 の Windows 11 向け）。

  使い方（PowerShell で、このリポジトリのフォルダから）:
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1

  やること（終わっている所は飛ばすので、何度流してもよい）:
    1. PC が ARM64 か・Python 3.13 があるかを見る
    2. Python の部品を入れる（requirements.txt）
    3. 作った exe（asr-worker と whisper-server）を GitHub の Release から取る
    4. 日本語専用のモデル parakeet を取る（-WithZipformer で zipformer も）
    5. 予備の whisper small を取り、8bit に軽くする
    6. Whispering 7.9.0 を入れる（-SkipWhispering で飛ばす）
    7. PC 起動時に動くよう登録し、今すぐ動かす（-NoRegister / -NoStart で飛ばす）

  前提: gh（GitHub CLI）にログイン済み（非公開リポジトリの Release を取るため）。
#>
param(
    [string]$Python = "",
    [switch]$WithZipformer,
    [switch]$SkipWhispering,
    [switch]$SkipModels,
    [switch]$NoRegister,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Repo = "IKEMENLTD/whisper-native"
$ReleaseTag = "v1.0.0"
$Tmp = Join-Path $env:TEMP "whisper-native-install"
New-Item -ItemType Directory -Force $Tmp | Out-Null

function Step($msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }
function Ok($msg) { Write-Host "   OK: $msg" -ForegroundColor Green }

# 途中で切れても続きから取り直す（回線が遅いと接続が切れるため）
# 取ったファイルが公式の物と同じかを SHA256 で確かめる（空なら大きさだけ）
function Test-Sha($path, $sha) {
    if (-not $sha) { return }
    if ((Get-FileHash -Algorithm SHA256 $path).Hash.ToLower() -ne $sha) {
        Remove-Item -Force $path
        throw "SHA256 が公式と違うので消して止めた: $path"
    }
}

function Get-Big($url, $dest, [long]$size, [string]$sha) {
    if ((Test-Path $dest) -and ((Get-Item $dest).Length -eq $size)) { Test-Sha $dest $sha; Ok "取得済み $(Split-Path -Leaf $dest)"; return }
    for ($i = 1; $i -le 30; $i++) {
        & curl.exe -sL -C - --retry 5 --retry-all-errors -o $dest $url
        if ((Test-Path $dest) -and ((Get-Item $dest).Length -ge $size)) { break }
        Start-Sleep -Seconds 3
    }
    if ((Get-Item $dest).Length -ne $size) { throw "取得の大きさが合わない: $dest" }
    Test-Sha $dest $sha
    Ok "取得した $(Split-Path -Leaf $dest)"
}

# ---- 1. PC と Python ----
Step "1. PC と Python を確かめる"
# CPU 本体で見る（x64 のエミュレーションで動く PowerShell だと環境変数は AMD64 になる）。12 = ARM64
if ((Get-CimInstance Win32_Processor | Select-Object -First 1).Architecture -ne 12) {
    throw "この PC は ARM64 ではない。Release の exe は ARM64 用なので、docs\setup.md の「自分で組む」で x64 用に組むこと"
}
Ok "ARM64"
if (-not $Python) {
    $cand = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"
    if (Test-Path $cand) { $Python = $cand }
    else {
        try { $Python = (& py -3.13 -c "import sys; print(sys.executable)").Trim() } catch { }
    }
}
if (-not $Python -or -not (Test-Path $Python)) {
    throw "Python 3.13 が見つからない。winget install Python.Python.3.13 で入れてから、もう一度流す（場所が違うなら -Python で渡す）"
}
$Pythonw = Join-Path (Split-Path -Parent $Python) "pythonw.exe"
Ok "Python: $Python"
if (-not (Test-Path "$env:WINDIR\System32\vcruntime140.dll")) {
    Write-Host "   Visual C++ の実行部品が無いので入れる"
    winget install --silent --accept-package-agreements --accept-source-agreements Microsoft.VCRedist.2015+.arm64
}
Ok "Visual C++ の実行部品"

# ---- 2. Python の部品 ----
Step "2. Python の部品を入れる"
& $Python -m pip install --disable-pip-version-check -q -r (Join-Path $Root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install に失敗" }
Ok "requirements.txt"

# ---- 3. 作った exe ----
Step "3. 作った exe を Release から取る"
$workerBin = Join-Path $Root "asr-worker\bin"
$serverBin = Join-Path $Root "build-clang\bin"
if ((Test-Path "$workerBin\asr-worker.exe") -and (Test-Path "$serverBin\whisper-server.exe")) {
    Ok "入っている"
} else {
    & gh release download $ReleaseTag -R $Repo -p "*.zip" -D $Tmp --clobber
    if ($LASTEXITCODE -ne 0) { throw "Release を取れなかった（gh auth login 済みか・$Repo を見られるか）" }
    Test-Sha (Join-Path $Tmp "asr-worker-win-arm64.zip") "78f7f6cbe1db344d3d7a7822212c376c079c543b8587e7dab0450fded00dd8e7"
    Test-Sha (Join-Path $Tmp "whisper-cpp-clang-win-arm64.zip") "6babf5ac883fb8fda1e898709d311c3539850d010063c4f5473b8946adda89d8"
    Expand-Archive -Force (Join-Path $Tmp "asr-worker-win-arm64.zip") $workerBin
    Expand-Archive -Force (Join-Path $Tmp "whisper-cpp-clang-win-arm64.zip") $serverBin
    Ok "asr-worker\bin と build-clang\bin"
}

# ---- 4. 日本語専用のモデル ----
$models = Join-Path $Root "engines\models"
New-Item -ItemType Directory -Force $models | Out-Null
$want = @(@{ name = "sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-35000-int8"; size = 489389564; sha = "4b0a800ef29f4f4c8667339bf6f60d5bfdc2852ddc9dc5741aea65b6f8d1306b" })
# zipformer は公式に SHA256 が出ていないので大きさだけで確かめる
if ($WithZipformer) { $want += @{ name = "sherpa-onnx-zipformer-ja-reazonspeech-2024-08-01"; size = 713097333; sha = "" } }
if (-not $SkipModels) {
    Step "4. 日本語専用のモデルを取る"
    foreach ($m in $want) {
        if (Test-Path (Join-Path $models "$($m.name)\tokens.txt")) { Ok "入っている $($m.name)"; continue }
        $arc = Join-Path $Tmp "$($m.name).tar.bz2"
        Get-Big "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$($m.name).tar.bz2" $arc $m.size $m.sha
        & tar.exe -xjf $arc -C $models
        if ($LASTEXITCODE -ne 0) { throw "展開に失敗: $arc" }
        Ok "展開した $($m.name)"
    }

    # ---- 5. 予備の whisper small ----
    Step "5. 予備の whisper small を取って 8bit に軽くする"
    $wdir = Join-Path $env:APPDATA "com.bradenwong.whispering\models\whisper"
    New-Item -ItemType Directory -Force $wdir | Out-Null
    $q8 = Join-Path $wdir "ggml-small-q8_0.bin"
    if (Test-Path $q8) { Ok "入っている ggml-small-q8_0.bin" }
    else {
        $full = Join-Path $wdir "ggml-small.bin"
        Get-Big "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin" $full 487601967 "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b"
        & "$serverBin\whisper-quantize.exe" $full $q8 q8_0 | Out-Null
        if (-not (Test-Path $q8)) { throw "8bit への変換に失敗" }
        Ok "ggml-small-q8_0.bin"
    }
}

# ---- 6. Whispering ----
if (-not $SkipWhispering) {
    Step "6. Whispering 7.9.0 を入れる（予備のショートカット入力。7.11 へは上げない）"
    $wexe = Join-Path $env:LOCALAPPDATA "Whispering\whispering.exe"
    if ((Test-Path $wexe) -and ((Get-Item $wexe).VersionInfo.ProductVersion -eq "7.9.0")) { Ok "7.9.0 が入っている" }
    else {
        $setup = Join-Path $Tmp "Whispering_7.9.0_x64-setup.exe"
        Get-Big "https://github.com/EpicenterHQ/epicenter/releases/download/v7.9.0/Whispering_7.9.0_x64-setup.exe" $setup 14320623 "674b2b3f38bf344eb4ea92ee9d21d10feef192a484d1fc0b65e38023d28db40d"
        Start-Process $setup -ArgumentList "/S" -Wait
        Ok "入れた（設定は docs\setup.md の「Whispering の設定」）"
    }
}

# ---- 7. 起動の登録 ----
$keeper = Join-Path $Root "voice-input-keeper.py"
$vbs = Join-Path $Root "start-voice-input.vbs"
$vbsText = "Set sh = CreateObject(""WScript.Shell"")`r`nsh.Run """"""$Pythonw"""" """"$keeper"""""", 0, False`r`n"
[IO.File]::WriteAllText($vbs, $vbsText, [Text.Encoding]::ASCII)
if (-not $NoRegister) {
    Step "7. PC 起動時に動くよう登録する"
    Set-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "VoiceInput" -Value """$Pythonw"" ""$keeper"""
    Ok "HKCU の Run に VoiceInput を登録"
}
if (-not $NoStart) {
    Step "今すぐ動かす"
    Start-Process wscript.exe -ArgumentList """$vbs"""
    Ok "動かした。15秒ほど待ってから、メモ帳で Win＋H を押したまま話し、離すと文字が入る"
}
Write-Host ""
Write-Host "終わり。記録は mic-button\ptt_win_h.log と voice-input-keeper.log。" -ForegroundColor Cyan
