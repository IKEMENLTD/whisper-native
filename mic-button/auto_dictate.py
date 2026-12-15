"""TKGOUマイクに声が入ったときだけ録音し、話し終わったら文字起こししてカーソル位置へ貼り付ける常駐スクリプト。

マイクの物理ボタンがOFFだと声が入らないので何も入力されない＝ONで話したときだけ入力される。
文字起こしは手元の whisper-server（127.0.0.1:8178・ARMネイティブ）に投げる。
"""
from __future__ import annotations

import argparse
import ctypes
import io
import logging
import queue
import sys
import threading
import time
import wave
from ctypes import wintypes
from pathlib import Path

import numpy as np
import pyperclip
import requests
import sounddevice as sd

SERVER = "http://127.0.0.1:8178/v1/audio/transcriptions"
RATE = 48000
BLOCK = 480  # 10ms
START_DB = -42.0  # この音量を超えたら話し始めとみなす
KEEP_DB = -50.0  # この音量を下回り続けたら話し終わりとみなす
START_MS = 120  # 話し始めと判定するのに必要な連続時間
END_SILENCE_MS = 1000  # 話し終わりと判定する無音の長さ
PRE_ROLL_MS = 400  # 話し始めの直前も含める
MIN_SPEECH_MS = 500  # これより短い音は咳・物音として捨てる
MAX_SEGMENT_S = 60  # 長すぎる発話はここで区切る

# 無音や雑音でWhisperが出しがちな決まり文句
HALLUCINATIONS = (
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございます",
    "チャンネル登録",
    "おやすみなさい",
    "お疲れ様でした",
    "字幕",
    "(音楽)",
    "(拍手)",
)

LOG_PATH = Path(__file__).with_name("auto_dictate.log")
log = logging.getLogger("auto_dictate")


def db(x: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return 20 * np.log10(rms) if rms > 0 else -200.0


def find_device(name: str) -> int:
    for i, d in enumerate(sd.query_devices()):
        if (
            name in d["name"]
            and d["max_input_channels"] > 0
            and sd.query_hostapis(d["hostapi"])["name"] == "Windows WASAPI"
        ):
            return i
    raise RuntimeError(f"マイクが見つかりません: {name}")


def to_wav(samples: np.ndarray) -> bytes:
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def transcribe(wav: bytes) -> str:
    r = requests.post(
        SERVER,
        files={"file": ("speech.wav", wav, "audio/wav")},
        data={"model": "ggml-small-q8_0", "language": "ja"},
        timeout=120,
    )
    r.raise_for_status()
    return " ".join(r.json().get("text", "").split()).strip()


# --- Ctrl+V を送る（SendInput） ---
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _key(vk: int, up: bool) -> INPUT:
    i = INPUT()
    i.type = INPUT_KEYBOARD
    i.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    return i


def paste(text: str) -> None:
    try:
        prev = pyperclip.paste()
    except Exception:
        prev = None
    pyperclip.copy(text)
    time.sleep(0.05)
    seq = (INPUT * 4)(_key(VK_CONTROL, False), _key(VK_V, False), _key(VK_V, True), _key(VK_CONTROL, True))
    ctypes.windll.user32.SendInput(4, seq, ctypes.sizeof(INPUT))
    time.sleep(0.4)
    if prev is not None:
        try:
            pyperclip.copy(prev)
        except Exception:
            pass


def worker(jobs: "queue.Queue[np.ndarray]", dry_run: bool) -> None:
    while True:
        seg = jobs.get()
        t0 = time.time()
        try:
            text = transcribe(to_wav(seg))
        except Exception:
            log.exception("文字起こしに失敗")
            continue
        sec = len(seg) / RATE
        if not text or any(h in text for h in HALLUCINATIONS):
            log.info("捨てた（%.1f秒の音・%.1f秒）: %r", sec, time.time() - t0, text)
            continue
        log.info("入力（%.1f秒の音・%.1f秒）: %s", sec, time.time() - t0, text)
        if not dry_run:
            paste(text)


def segmenter(blocks, jobs: "queue.Queue[np.ndarray]") -> None:
    """10msごとの音を受け取り、話し始め〜話し終わりの区間を切り出して jobs へ渡す。"""
    pre = int(PRE_ROLL_MS / 10)
    history: list[np.ndarray] = []
    seg: list[np.ndarray] = []
    loud = quiet = 0
    talking = False
    for b in blocks:
        level = db(b)
        if not talking:
            history.append(b)
            history = history[-pre:]
            loud = loud + 1 if level > START_DB else 0
            if loud * 10 >= START_MS:
                talking, seg, quiet = True, list(history), 0
            continue
        seg.append(b)
        quiet = quiet + 1 if level < KEEP_DB else 0
        too_long = len(seg) * 10 >= MAX_SEGMENT_S * 1000
        if quiet * 10 >= END_SILENCE_MS or too_long:
            voiced = len(seg) - quiet
            if voiced * 10 >= MIN_SPEECH_MS:
                jobs.put(np.concatenate(seg))
            talking, loud, history = False, 0, []


def mic_blocks(device: int):
    q: "queue.Queue[np.ndarray]" = queue.Queue()

    def cb(indata, frames, t, status):
        q.put(indata[:, 0].copy())

    while True:
        try:
            with sd.InputStream(device=device, channels=1, samplerate=RATE, blocksize=BLOCK, callback=cb):
                log.info("マイク待機中（デバイス %d）", device)
                while True:
                    yield q.get()
        except Exception:
            log.exception("マイクが外れた／開けない。5秒後に再接続")
            time.sleep(5)
            device = find_device(ARGS.mic)


def wav_blocks(path: str):
    with wave.open(path) as w:
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    x = np.interp(np.arange(0, len(x), sr / RATE), np.arange(len(x)), x).astype(np.float32)
    x = np.concatenate([np.zeros(RATE), x, np.zeros(RATE * 2)]).astype(np.float32)
    for i in range(0, len(x) - BLOCK, BLOCK):
        yield x[i : i + BLOCK]


def main() -> None:
    global ARGS
    p = argparse.ArgumentParser()
    p.add_argument("--mic", default="TKGOU")
    p.add_argument("--wav", help="マイクの代わりにこのWAVを流す（試験用）")
    p.add_argument("--dry-run", action="store_true", help="貼り付けずにログへ出すだけ")
    ARGS = p.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8"), logging.StreamHandler(sys.stdout)],
    )
    jobs: "queue.Queue[np.ndarray]" = queue.Queue()
    t = threading.Thread(target=worker, args=(jobs, ARGS.dry_run), daemon=True)
    t.start()
    blocks = wav_blocks(ARGS.wav) if ARGS.wav else mic_blocks(find_device(ARGS.mic))
    segmenter(blocks, jobs)
    if ARGS.wav:
        while not jobs.empty():
            time.sleep(0.2)
        time.sleep(8)


if __name__ == "__main__":
    main()
