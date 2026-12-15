# 入れ方（全手順）

この手順で、今の PC（2026-12-02 時点）と同じ状態になります。
各手順に「確かめ方」があります。通らなければ次へ進まないでください。

- 早く済ませたい → [A. 一発で入れる](#a-一発で入れる)
- 中身を分かって入れたい・スクリプトが途中で止まった → [B. 手で入れる](#b-手で入れる)
- exe を自分で組みたい・x64 の PC → [C. exe を自分で組む](#c-exe-を自分で組む)
- 予備のショートカット入力も使う → [D. Whispering の設定](#d-whispering-の設定任意)

---

## 先に知っておくこと（落とし穴）

1. **Python の部品は ARM64 でなくてよい**。この PC の Python 3.13.5 は x64 版（エミュレーションで動く）。重い処理は ARM64 の exe 側でやるので遅くならない
2. **cmd と vbs のファイルは英字だけで書く**（日本語の rem が命令として読まれて止まることがある）。例外の `stop-voice-input.cmd` は先頭で `chcp 65001` にしてある
3. **Whispering は 7.9.0 から上げない**。7.11 には whisper.cpp が入っていない。アプリに出る「Update available」は押さない
4. **Whispering の窓は×で閉じない**（アプリごと終わる）。見張り役が数秒で起こし直すが、隠すのは右下のアイコンの右クリック →「Hide Window」
5. 試すときは**貼り付け先に気をつける**。録音を止めると前面の窓に貼られる。試験は `--dry-run`（貼らない）で
6. **whisper-server を `-t 12`（全コア）で動かさない**。他のアプリと取り合って 5〜10 倍遅くなる。今は `-t 8`

---

## A. 一発で入れる

必要なもの：ARM64 の Windows 11・Python 3.13・gh（GitHub CLI にログイン済み）・USB マイク

```powershell
winget install Python.Python.3.13          # 入っていなければ
winget install GitHub.cli                  # 入っていなければ → gh auth login
gh repo clone IKEMENLTD/whisper-native $env:USERPROFILE\whisper-native
cd $env:USERPROFILE\whisper-native
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

取るもの：Parakeet のモデル 490MB・Whisper small 490MB・Whispering 14MB・exe 25MB。終わっている所は飛ばすので、途中で止まっても同じコマンドをもう一度流せば続きから進みます。

| 付けられる指定 | 意味 |
|---|---|
| `-Python C:\...\python.exe` | Python の場所を指定する |
| `-WithZipformer` | zipformer（いちばん速い・句読点なし）のモデルも取る（713MB） |
| `-SkipWhispering` | Whispering を入れない |
| `-NoRegister` / `-NoStart` | 起動時の登録をしない／今は動かさない |

**確かめ方**（[B の手順 7](#手順-7-確かめる) と同じ）：メモ帳で Win＋H を押したまま「テストです」と話して離す → 「テストです。」が入る。

---

## B. 手で入れる

`＜ユーザー＞` は Windows のユーザー名に置き換えてください。置き場所は `C:\Users\＜ユーザー＞\whisper-native`（以下 `ROOT`）。

### 手順 1 PC とマイクを確かめる

```powershell
$env:PROCESSOR_ARCHITECTURE                                   # ARM64 なら Release の exe がそのまま使える
Get-PnpDevice -Class AudioEndpoint | ft Status,FriendlyName -auto
```

確かめ方：使うマイクが `Status=OK` で出る。

マイクの選び方：`mic-button\ptt_win_h.py` の `PREFERRED_MIC = "TKGOU"` が名前に入っているマイクを優先し、無ければ Windows の既定の入力を使います。別のマイクを優先したいときはこの文字を自分のマイク名の一部に書き換えます。挿し抜きは数秒で追いかけます。

### 手順 2 Python の部品を入れる

```powershell
python -m pip install -r ROOT\requirements.txt
```

確かめ方：`python -c "import numpy, sounddevice, requests, scipy, pyperclip"` がエラーなしで終わる。

### 手順 3 exe を置く

GitHub の Release `v1.0.0` から2つの zip を取って展開します。

```powershell
gh release download v1.0.0 -R IKEMENLTD/whisper-native -p "*.zip" -D $env:TEMP
Expand-Archive $env:TEMP\asr-worker-win-arm64.zip        ROOT\asr-worker\bin
Expand-Archive $env:TEMP\whisper-cpp-clang-win-arm64.zip ROOT\build-clang\bin
```

| zip | 中身 |
|---|---|
| `asr-worker-win-arm64.zip` | `asr-worker.exe`（自作）・`sherpa-onnx-c-api.dll`・`onnxruntime.dll`・`onnxruntime_providers_shared.dll`（sherpa-onnx v2.0.3） |
| `whisper-cpp-clang-win-arm64.zip` | `whisper-server.exe`・`whisper-cli.exe`・`whisper-quantize.exe`（whisper.cpp v1.9.5 を clang で組んだもの） |

`asr-worker.exe` は Visual C++ の実行部品（ARM64）が要ります。無ければ `winget install Microsoft.VCRedist.2015+.arm64`。

確かめ方：`ROOT\asr-worker\bin\asr-worker.exe` を引数なしで動かすと `failed to create recognizer` と出て終わる（＝ DLL は読めている）。

### 手順 4 日本語専用のモデルを置く

```powershell
mkdir ROOT\engines\models
cd ROOT\engines\models
curl.exe -L -C - -O https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-35000-int8.tar.bz2
tar.exe -xjf sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-35000-int8.tar.bz2
```

大きさは 489,389,564 バイト。途中で切れたら同じ curl をもう一度（`-C -` で続きから取る）。

zipformer も使うなら同じ場所に `sherpa-onnx-zipformer-ja-reazonspeech-2024-08-01.tar.bz2`（713,097,333 バイト）。

確かめ方：`ROOT\engines\models\sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-35000-int8\model.int8.onnx` と `tokens.txt` がある。

### 手順 5 予備の Whisper small を置く

```powershell
$d = "$env:APPDATA\com.bradenwong.whispering\models\whisper"; mkdir $d -Force; cd $d
curl.exe -L -C - -O https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin
Get-FileHash ggml-small.bin          # 1BE3A9B2063867B937E64E2EC7483364A79917E157FA98C5D94B5C1FFFEA987B
ROOT\build-clang\bin\whisper-quantize.exe ggml-small.bin ggml-small-q8_0.bin q8_0
```

確かめ方：大きさ 487,601,967 バイト・SHA256 が上の値・`ggml-small-q8_0.bin` ができる。

この置き場所は Whispering と共用で、`start-server.cmd` がここを読みます。

### 手順 6 起動を登録する

`ROOT\start-voice-input.vbs` を作ります（Python の場所は自分の PC に合わせる）：

```vbs
Set sh = CreateObject("WScript.Shell")
sh.Run """C:\Users\＜ユーザー＞\AppData\Local\Programs\Python\Python313\pythonw.exe"" ""C:\Users\＜ユーザー＞\whisper-native\voice-input-keeper.py""", 0, False
```

PC の起動時に動くよう登録します：

```powershell
Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run -Name VoiceInput `
  -Value '"C:\Users\＜ユーザー＞\AppData\Local\Programs\Python\Python313\pythonw.exe" "C:\Users\＜ユーザー＞\whisper-native\voice-input-keeper.py"'
```

`start-voice-input.vbs` をダブルクリックして動かします。

確かめ方：`ROOT\voice-input-keeper.log` に「見張り役を始めた」、`ROOT\mic-button\ptt_win_h.log` に「Win＋H の録音を始めた」「マイクを開いた」「日本語の文字起こし（parakeet）を読み込んだ」が出る。

### 手順 7 確かめる

1. **新しい**メモ帳を開く（前のタブが戻ることがあるので、自分のファイルに貼らないよう注意）
2. Win＋H を押したまま「今日は音声入力のテストをしています」と話して離す
3. 1 秒ほどで文が入る

確かめ方：`ptt_win_h.log` に `入力（parakeet・2.4秒押した・0.4秒・音の山0.2xx）: 今日は音声入力のテストをしています。` のような行が出る。

- 「parakeet」でなく「whisper」と出る → 日本語専用の部品が動いていない。`mic-button\asr_worker.log` を見る
- 音の山が 0.000 → マイクから音が来ていない → [困ったとき](troubleshooting.md)

貼らずに試したいとき（キーを送る試験にも反応させる）：

```powershell
stop-voice-input.cmd   # 先に常駐を止める
python ROOT\mic-button\ptt_win_h.py --dry-run --accept-injected
```

---

## C. exe を自分で組む

Release の exe を使わずに組むときの手順です。x64 の PC はこちらで（`arm64` を `x64` に、sherpa-onnx を x64 版に読み替える。x64 での実機確認はしていません）。

必要なもの：Visual Studio 2022 Community（C++ のデスクトップ開発・ARM64 のビルドツール。cmake と ninja は同梱）

### C-1 clang を置く

MSVC で組んだ whisper-server は、音を読む段階が毎回 5 秒かかります（clang なら 0.9 秒）。必ず clang で組みます。

```powershell
# 771MB。Windows の tar は .tar.zst を解けないので .tar.xz を取る
curl.exe -L -C - -o ROOT\toolchain\llvm.tar.xz https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.4/clang+llvm-23.1.4-aarch64-pc-windows-msvc.tar.xz
tar.exe -xf ROOT\toolchain\llvm.tar.xz -C ROOT\toolchain
```

置き場所：`ROOT\toolchain\clang+llvm-23.1.4-aarch64-pc-windows-msvc\`

### C-2 whisper-server を組む

```powershell
git clone --depth 1 --branch v1.9.5 https://github.com/ggml-org/whisper.cpp ROOT\src
$vs = "C:\Program Files\Microsoft Visual Studio\2022\Community"
$tc = "ROOT\toolchain\clang+llvm-23.1.4-aarch64-pc-windows-msvc\bin"
cmd /c "`"$vs\VC\Auxiliary\Build\vcvarsall.bat`" arm64 && cmake -S ROOT\src -B ROOT\build-clang -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=$tc\clang-cl.exe -DCMAKE_CXX_COMPILER=$tc\clang-cl.exe -DCMAKE_LINKER=$tc\lld-link.exe -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_SDL2=OFF -DGGML_OPENMP=OFF -DGGML_CPU_ARM_ARCH=armv8.7-a+fp16+dotprod+i8mm && cmake --build ROOT\build-clang -j 8 --target whisper-server whisper-cli whisper-quantize"
```

- `GGML_OPENMP=OFF`：OpenMP 版は大きいモデルで遅い
- `GGML_CPU_ARM_ARCH`：Snapdragon X Elite の速い計算（fp16・dotprod・i8mm）を使う。別の CPU なら合わせる
- GPU（OpenCL・Adreno）版はモデル読み込みで落ちる（0xC0000005）ので使わない

確かめ方：`ROOT\build-clang\bin\whisper-server.exe` ができる。`start-server.cmd` を動かして 10 秒ほど後に `curl.exe -s -o NUL -w "%{http_code}" http://127.0.0.1:8178/` が `200` を返す（`server.log` の末尾は `whisper_init_state: compute buffer (decode) = ...`）。

### C-3 asr-worker を組む

```powershell
cd ROOT\engines\sherpa
curl.exe -L -O https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.3/sherpa-onnx-v2.0.3-win-arm64-shared-MD-Release-no-tts.tar.bz2
tar.exe -xjf sherpa-onnx-v2.0.3-win-arm64-shared-MD-Release-no-tts.tar.bz2
ROOT\asr-worker\build.cmd
```

`build.cmd` は clang-cl で `asr_worker.c` を組み、sherpa-onnx の DLL 3つを `asr-worker\bin\` へ写します。最後に `built` と出れば成功。

確かめ方：手順 3 の確かめ方と同じ。

---

## D. Whispering の設定（任意）

Win＋H とは別に、Ctrl＋Shift＋**:** で録音を始めて止める予備の入力です。文字起こしは手元の whisper-server（small）に投げます。使わないなら入れなくても Win＋H は動きます（見張り役の記録 `voice-input-keeper.log` に「見回り中にエラー（続ける）」が30秒ごとに出るだけ）。

1. 入れる：`gh release download v7.9.0 -R EpicenterHQ/epicenter -p "Whispering_7.9.0_x64-setup.exe"` → `/S` で入れる
2. 設定は画面の localStorage「whispering-settings」に JSON で入っています。デバッグ口つきで起こして書き換えるのが確実です（**ユーザーの Chrome とは別のポート 9345**）：

```powershell
stop-voice-input.cmd
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=9345"
Start-Process "$env:LOCALAPPDATA\Whispering\whispering.exe"
```

Playwright の `connect_over_cdp("http://127.0.0.1:9345")` で画面に入り、次を実行：

```js
const s = JSON.parse(localStorage.getItem('whispering-settings') || '{}');
s['transcription.selectedTranscriptionService'] = 'speaches';   // 手元のサーバーへ送る
s['transcription.speaches.baseUrl'] = 'http://127.0.0.1:8178';
s['transcription.speaches.modelId'] = 'ggml-small-q8_0';
s['transcription.outputLanguage'] = 'ja';
s['recording.method'] = 'cpal';
s['recording.cpal.deviceId'] = 'マイク (TKGOU PnP USB Microphone)';   // 自分のマイク名
s['recording.mode'] = 'manual';
s['transcription.writeToCursorOnSuccess'] = true;
s['transcription.copyToClipboardOnSuccess'] = true;
s['transcription.simulateEnterAfterOutput'] = false;   // 勝手に送信しない
s['shortcuts.global.toggleManualRecording'] = 'Control+Shift+;';
s['shortcuts.global.pushToTalk'] = 'Alt+Shift+D';
localStorage.setItem('whispering-settings', JSON.stringify(s)); location.reload();
```

- 設定の JSON が無い（初めて起こした直後）ときは、先に画面で「Settings → Transcription」を一度開く
- 設定画面は URL を直接打つと真っ黒になる。画面のリンクから移る
- **日本語キーボードではキーがずれる**：`Control+Shift+;` は物理キーの「**:**」、取り消し `Control+Shift+'` は「**^**」
- 終わったら Whispering を閉じ、`start-voice-input.vbs` で普段どおり動かす（デバッグ口なしで起きる）
