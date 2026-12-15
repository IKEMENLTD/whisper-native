# 無料・PC の中だけで動く日本語の音声入力（Win＋H）

**Win＋H を押している間だけ録音し、離すとカーソルのある場所に日本語の文が貼られる**音声入力です。
文字にする処理は全部この PC の中で動きます（無料・回数の制限なし・ネット不要・声は外へ出ない）。

- 速さ：離してから、短い文なら **0.3〜1 秒**、30〜45 秒話した長い文でも 2〜4 秒で貼られる（実測）
- 正確さ：日本語専用のモデル **NVIDIA Parakeet（0.6B・日本語）** を使用。文字の誤りは前の Whisper small の約半分
- PC を起動すると自動で立ち上がり、落ちても見張り役が起こし直す
- Windows 標準の音声入力（Win＋H）は横取りするので開かない

動作を確かめた PC：Snapdragon X Elite（ARM64 版 Windows 11）＋ USB マイク TKGOU UM6（2026-12-02 時点の構成）

---

## 毎日の使い方

| やりたいこと | 操作 |
|---|---|
| 話して入力する | **Win＋H を押したまま話す → 離す**（押すと開始の合図の音、離すと終わりの合図の音。続けて文字が貼られる） |
| よく間違える言葉を直す | `言い換え.txt` に `左→右` を1行足して保存（例 `クロード→Claude`）。再起動は要らない |
| 文字にする部品を替える | `文字起こしの部品.txt` の1語を `parakeet` / `zipformer` / `whisper` に書き換えて保存 |
| 手がかりの言葉を足す（zipformer・whisper のとき） | `よく使う言葉.txt` に1行1語 |
| 全部止める | `stop-voice-input.cmd` をダブルクリック |
| また動かす | `start-voice-input.vbs` をダブルクリック |
| 予備のショートカット（Whispering） | Ctrl＋Shift＋**:**（日本語キーボードではコロンのキー）で録音の開始と停止 |

- 0.4 秒より短い押し方は押し間違いとして捨てます。押し続けられるのは 120 秒まで
- 離した後に3つ目の合図の音（Windows の「聞き取れませんでした」の音）が鳴って何も貼られないとき＝マイクから音が来ていません（自動で直します。続くときは [困ったとき](docs/troubleshooting.md)）

---

## しくみ

```
 PC 起動
   └─ HKCU の Run「VoiceInput」 → pythonw voice-input-keeper.py（見張り役・5秒ごとに見回る）
         ├─ mic-button\ptt_win_h.py   … Win＋H の本体（落ちたら起こし直す）
         ├─ whisper-server.exe         … 予備の文字起こし（127.0.0.1:8178・Whisper small 8bit）
         └─ Whispering 7.9.0           … 予備のショートカット入力（窓は隠して通知領域だけ）

 Win＋H を押す
   └─ ptt_win_h.py：キーを低い層で横取り → 開きっぱなしのマイクから「押す0.3秒前〜離すまで」の音を取る
         └─ asr_ja.py → asr-worker.exe（自作の C・sherpa-onnx）→ Parakeet で文字に
               │   ※ 標準入出力で受け渡し＝ネットワークの口を開けない
               └─ 失敗したら whisper-server へ回す（5分間）
         └─ 言い換え.txt を当てる → クリップボード経由で Ctrl+V → 元のクリップボードを戻す
         └─ 直近 300 件の録音を mic-button\recordings\ に残す（自分の声で測り直す材料）
```

---

## 新しい PC に入れる

ARM64 の Windows 11 なら、ほぼ一発で入ります。

```powershell
gh repo clone IKEMENLTD/whisper-native $env:USERPROFILE\whisper-native
cd $env:USERPROFILE\whisper-native
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

細かい手順・自分で exe を組む方法・Whispering の設定・x64 の PC の場合は **[docs/setup.md](docs/setup.md)**。

Claude Code に任せるときの依頼文：

```
~/whisper-native の docs/setup.md の手順どおりに、この PC へ Win＋H の音声入力を入れて。
確かめ方まで自分で実行して、結果を日本語で報告して。マイクは「＜自分のマイク名＞」。
```

---

## 資料

| 資料 | 中身 |
|---|---|
| [docs/setup.md](docs/setup.md) | 入れ方の全手順（一発スクリプト・手作業・自分で組む・Whispering の設定・確かめ方） |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 困ったとき（貼られない・「うん。」だけ・遅い・ショートカットが効かない） |
| [docs/decisions.md](docs/decisions.md) | 測った数字と、なぜこの形にしたか（踏んだ落とし穴の全部） |

## フォルダの中身

| ファイル | 役割 |
|---|---|
| `voice-input-keeper.py` | 見張り役。3つの部品が動いていなければ起こす |
| `mic-button\ptt_win_h.py` | Win＋H の本体（キーの横取り・マイク・文字起こし・貼り付け） |
| `mic-button\asr_ja.py` | 日本語専用の部品を呼ぶ係・言い換えの処理 |
| `mic-button\auto_dictate.py` | 貼り付けの関数（`paste`）をここから使う。自動入力の機能は止めてある |
| `asr-worker\asr_worker.c` / `build.cmd` | sherpa-onnx の C API を呼ぶ小さな exe（ソース） |
| `start-server.cmd` / `start-server-hidden.vbs` | whisper-server の起動 |
| `stop-voice-input.cmd` | 全部止める |
| `start-voice-input.vbs` | 全部動かす（install.ps1 がこの PC の場所で作る・git には入れない） |
| `文字起こしの部品.txt` / `言い換え.txt` / `よく使う言葉.txt` | 本人が触る設定 |
| `scripts\install.ps1` | 新しい PC に入れるスクリプト |

git に入れていないもの（大きい・個人の声）：`engines\`（モデル 2.4GB）・`toolchain\`（clang 3.7GB）・`build*\`・`models\`・`src\`（whisper.cpp）・`mic-button\recordings\`・記録（*.log）。exe は GitHub の Release `v1.0.0` に置いてあります。
