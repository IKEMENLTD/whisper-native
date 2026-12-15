"""Win＋H を押している間だけ録音し、離したらこのパソコンの中で文字にしてカーソル位置へ貼り付ける常駐スクリプト。

- 文字にする部品は ../文字起こしの部品.txt で選ぶ（既定 parakeet＝日本語専用・11/25 に small の誤りを約半分にした）。
  日本語専用の部品は asr_ja.py が asr-worker.exe を子プロセスで持って呼ぶ（ネットワークの口は開けない）。
  失敗したときは手元の whisper-server（127.0.0.1:8178・small）へ回す。
- 文字になった後、../言い換え.txt の組で置き換える（カタカナの英語名→英字など）。
- 直近の録音は recordings/ に残す（このパソコンの中だけ。自分の声で正確さを測り直すため。KEEP_RECORDINGS=0 で止まる）。

- Win＋N も同じように録って文字にし、貼る代わりに「声の操作」（~/.veteran-ai/operator）へ渡す。無ければ Win＋N は横取りしない。

- Windows 標準の音声入力（Win＋H）は、このスクリプトがキーを横取りするので開かない。
- 押してからマイクを開くと毎回 0.33 秒遅れて話し始めが切れる（実測）ので、マイクは開いたままにし、
  押した瞬間の 0.3 秒前から拾う。音は押している間の分しか残さず、それ以外は捨てる（外へも送らない）。
- マイクは TKGOU があればそれ、無ければ Windows の既定の入力。挿し抜きは数秒で追いかける。
- 加工なしの道（予備）も並べて録る。加工ありの道が全部ゼロ・同じ音の繰り返しになったら、予備の音を文字にする。
  両方だめなら貼らない（合図の音だけ）。どちらの場合も、押していない間に見つけた場合も、独占で一度開いて
  Windows の音声の道を作り直す（11/26〜27 の「うん。」と、12/03 の音の凍りの対策）。

見張り役（../voice-input-keeper.py）が起こす。記録は同じフォルダの ptt_win_h.log。
試すとき: --accept-injected（SendInput で送ったキーにも反応）＋ --dry-run（貼り付けず記録だけ）。
"""
from __future__ import annotations

import argparse
import collections
import ctypes
import io
import json
import logging
import logging.handlers
import queue
import os
import re
import subprocess
import sys
import threading
import time
import wave
import winsound
from ctypes import wintypes
from pathlib import Path

import numpy as np
import requests
import sounddevice as sd

import asr_ja
from auto_dictate import INPUT, _key, paste

HERE = Path(__file__).resolve().parent
ENGINE_PATH = HERE.parent / "文字起こしの部品.txt"  # parakeet / zipformer / qwen3 / whisper のどれか1語
DEFAULT_ENGINE = "parakeet"
ENGINES = {"parakeet", "zipformer", "qwen3", "whisper"}
REWRITES_PATH = HERE.parent / "言い換え.txt"
RECORD_DIR = HERE / "recordings"
KEEP_RECORDINGS = 300  # 残す録音の数（古いものから消す）。0 で残さない
LOG_PATH = HERE / "ptt_win_h.log"
MUTEX_NAME = "Local\\voice-input-ptt"
SERVER = "http://127.0.0.1:8178/v1/audio/transcriptions"
# 正しく書いてほしい言葉の一覧（1行1語）。毎回読み直すので、保存すれば次の録音から効く
WORDS_PATH = HERE.parent / "よく使う言葉.txt"
PROMPT_MAX_CHARS = 200  # Whisper の手がかりは長すぎると後ろが切られるので、この字数で止める

PREFERRED_MIC = "TKGOU"
PRE_ROLL_S = 0.3  # 押した瞬間より前も含める長さ
MIN_HOLD_S = 0.4  # これより短い押し方は押し間違いとして捨てる
MAX_HOLD_S = 120  # 押しっぱなしの上限
SILENT_REOPEN_S = 3.0  # マイクから音がこの秒数届かなければ開き直す
# 11/26〜27 の「何を話しても『うん。』」対策。Windows の共有の道（音声の加工）が全部ゼロを出し続け、
# 日本語の部品が無音から「うん。」「あっ。」を作って貼っていた（独占で開くと声は来ていた＝マイク本体は無事）。
SILENT_PEAK = 1e-4  # 録った音の一番大きい所がこれ未満なら「音が来ていない」（16bit で3目盛り。静かな部屋でも 1e-3 はある）
ZERO_REPAIR_S = 8.0  # 押していない間もマイクの音がこの秒数ずっとゼロなら、道を作り直す
REPAIR_GAP_S = 120.0  # 作り直しても戻らないとき（ミュート・プライバシーで止めている時など）の次の試しまでの間。倍々に延ばす
REPAIR_GAP_MAX_S = 1800.0
IDLE_REPAIR_MAX = 4  # 音が戻らないまま押していない間に作り直すのはこの回数まで（120+240+480秒＝約14分試して止める）
# 12/03：ゼロではなく、同じ10ミリ秒の音が1目盛りも違わず繰り返され続けた（Windows の音の加工だけが凍り、加工なしの道は生きていた）。
# 本物の音は小数の端まで一致しないので、直前の塊のどれかと完全に同じ塊は「死んだ音」と数える
REPEAT_LOOKBACK = 10  # 何塊（1塊10ミリ秒）前まで見比べるか
DEAD_RUN_S = 1.0  # 録音の中に死んだ音がこの秒数続いていたら、加工なしの道で録った方を使う
REPEAT_TOTAL_S = 0.3  # 同じ音の繰り返しは、とびとびでも合わせてこの秒数あれば壊れている（本物の音では起きない）
REPEAT_TOL = 1e-3  # 山に対してこの割合より小さい違いは「同じ」と見る
MISSING_S = 0.5  # 押した長さよりこの秒数以上短く、2割以上足りない録音は、途中で音が届かなくなったと見る
RAW_REPAIR_DELAY_S = 3.0  # 予備の音を使った後の作り直しは、すぐ押し直した声を切らないようこの秒数待つ
EXCLUSIVE_KICK_S = 0.3  # 作り直しで独占して開いておく長さ（この間の音は使わず捨てる）
SWITCH_CHECK_S = 3.0  # TKGOU の挿し抜きを見る間隔
SWITCH_MIN_GAP_S = 30.0  # 切り替えの開き直しはこの間隔より詰めない
REHOOK_MS = 60_000  # Windows が黙って外したときのため、キーの横取りを付け直す間隔
SOUND_ON = r"C:\Windows\Media\Speech On.wav"
SOUND_OFF = r"C:\Windows\Media\Speech Off.wav"
SOUND_NO_AUDIO = r"C:\Windows\Media\Speech Misrecognition.wav"  # 音が来ていなかったので貼らなかった合図

# Whisper が無音や物音で出しがちな文。全文がこれと同じときだけ捨てる（話した「お疲れ様でした」は残す）
NOISE_ONLY = {
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございます",
    "チャンネル登録よろしくお願いします",
    "チャンネル登録お願いします",
}
# 日本語の部品が無音・ごく小さい雑音から作る言葉（11/27 実測：無音15秒→うん・1秒→あっ・雑音→ピ）。
# 長く押したのに全文がこれだけなら、話していないと見なして捨てる（短く押して「うん」と言ったのは残す）
SILENCE_WORDS = {"うん", "ん", "あ", "あっ", "ピ"}
SILENCE_WORD_MIN_HOLD_S = 3.0
SOUND_TAG = re.compile(r"[（(\[［【][^）)\]］】]{1,8}[）)\]］】]")  # (音楽) （拍手） [笑] など

WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_TIMER = 0x0113
LLKHF_INJECTED = 0x10
VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
VK_LWIN, VK_RWIN, VK_H, VK_N = 0x5B, 0x5C, 0x48, 0x4E
OPERATOR = Path.home() / ".veteran-ai" / "operator"  # 声の操作の置き場（正本は IKEMENLTD/veteran-ai-windows-partner の app/operator）
OPERATOR_MUTEX = "Local\\veteran-voice-operator"
VK_MASK = 0xE8  # 割り当ての無いキー。Win を「単独で押した」と見なさせず、スタートを開かせないために送る
ERROR_ALREADY_EXISTS = 183

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")

log = logging.getLogger("ptt_win_h")


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class WAVEINCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", wintypes.DWORD),
        ("wChannels", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
    ]


LowLevelKeyboardProc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, LowLevelKeyboardProc, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
winmm.waveInGetNumDevs.restype = wintypes.UINT
winmm.waveInGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(WAVEINCAPSW), wintypes.UINT]
winmm.waveInGetDevCapsW.restype = wintypes.UINT


def is_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def win_is_down() -> bool:
    return is_down(VK_LWIN) or is_down(VK_RWIN)


def send_mask_key() -> None:
    seq = (INPUT * 2)(_key(VK_MASK, False), _key(VK_MASK, True))
    user32.SendInput(2, seq, ctypes.sizeof(INPUT))


def play(path: str) -> None:
    try:
        winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        log.exception("合図の音を鳴らせなかった")


def preferred_mic_plugged() -> bool:
    """TKGOU が今つながっているか（MME の一覧は挿し抜きがすぐ映るので、こちらで見る）。"""
    caps = WAVEINCAPSW()
    for i in range(winmm.waveInGetNumDevs()):
        if winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0 and PREFERRED_MIC in caps.szPname:
            return True
    return False


def pick_device() -> int:
    api_index, wasapi = next((i, h) for i, h in enumerate(sd.query_hostapis()) if h["name"] == "Windows WASAPI")
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and d["hostapi"] == api_index and PREFERRED_MIC in d["name"]:
            return i
    if wasapi["default_input_device"] < 0:
        raise RuntimeError("使えるマイクが無い")
    return int(wasapi["default_input_device"])


def reload_audio_devices() -> None:
    """挿し抜きを機器の一覧へ映すため、音の部品（PortAudio）を読み直す（約30ms）。

    読み直しの後半が一度失敗すると部品は閉じたままになり、次の「閉じる」が必ず失敗して二度と開けなくなる
    （別の係の見直し 11/27）。閉じたままのときは閉じずに開くだけにする。
    """
    if getattr(sd, "_initialized", 1) > 0:
        sd._terminate()
    sd._initialize()


def to_wav(samples: np.ndarray, rate: int) -> bytes:
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def load_prompt() -> str:
    """よく使う言葉.txt を「、」でつないだ手がかりの文にする。ファイルが無ければ手がかり無し。"""
    prompt = "、".join(load_words())[:PROMPT_MAX_CHARS]
    return prompt + "。" if prompt else ""


def transcribe(wav: bytes) -> str:
    data = {"language": "ja", "response_format": "json"}
    prompt = load_prompt()
    if prompt:
        data["prompt"] = prompt
    r = requests.post(SERVER, files={"file": ("speech.wav", wav, "audio/wav")}, data=data, timeout=120)
    r.raise_for_status()
    return " ".join(r.json().get("text", "").split()).strip()


def clean(text: str) -> str:
    text = SOUND_TAG.sub("", text).strip()
    return "" if text.rstrip("。.!！?？ ") in NOISE_ONLY else text


def load_words() -> list[str]:
    """よく使う言葉.txt の言葉（1行1語・# の行は飛ばす）。どの文字コードで保存されても読む。"""
    text = asr_ja.read_text_any(WORDS_PATH) or ""
    return [w.strip() for w in text.splitlines() if w.strip() and not w.lstrip().startswith("#")]


def chosen_engine() -> str:
    """../文字起こしの部品.txt の最初の言葉。無い・読めない・知らない言葉なら既定の部品。"""
    for line in (asr_ja.read_text_any(ENGINE_PATH) or "").splitlines():
        word = line.strip().lower()
        if word and not word.startswith("#"):
            return word if word in ENGINES else DEFAULT_ENGINE
    return DEFAULT_ENGINE


class JaEngine:
    """選ばれた日本語専用の部品を1つ読み込んだまま持つ。部品や手がかりの言葉が変わったら読み直す。"""

    def __init__(self) -> None:
        self.worker: asr_ja.AsrWorker | None = None
        self.key: tuple[str, float] | None = None
        self.lock = threading.Lock()
        self.hotwords_file = HERE / "asr_hotwords.txt"
        self.rest_until = 0.0  # 日本語の部品が失敗した後、この時刻までは起こし直さず whisper へ回す

    FAIL_REST_S = 300  # 失敗したら5分は whisper で続ける（起動が固まる部品を毎回待たないため）

    def _words_mtime(self) -> float:
        try:
            return WORDS_PATH.stat().st_mtime
        except OSError:
            return 0.0

    def _preset(self, name: str) -> asr_ja.Preset:
        if name == "zipformer":
            words = load_words()
            if not words:
                return asr_ja._zipformer(None)
            self.hotwords_file.write_text("\n".join(words) + "\n", encoding="utf-8")
            return asr_ja._zipformer(self.hotwords_file)
        if name == "qwen3":
            return asr_ja._qwen3(",".join(w.replace(",", " ") for w in load_words()))
        return asr_ja._parakeet()

    def get(self, name: str) -> asr_ja.AsrWorker:
        key = (name, self._words_mtime() if name in ("zipformer", "qwen3") else 0.0)
        with self.lock:  # 先に読み込む係と文字起こしの係が同時に来ても1つだけ持つ
            if self.worker is None or key != self.key:
                if self.worker is not None:
                    self.worker.close()
                self.worker = asr_ja.AsrWorker(self._preset(name))
                self.key = key
            return self.worker

    def preload(self) -> None:
        try:
            name = chosen_engine()
            if name == "whisper":
                return
            w = self.get(name)
            w.ensure_started()
            w.transcribe(np.zeros(16000, dtype=np.float32), 16000)  # 1回目だけ遅いので、無音で一度回しておく
        except Exception:
            log.exception("日本語の文字起こしを先に読み込めなかった（使うときにもう一度試す）")

    def transcribe(self, audio: np.ndarray, rate: int) -> tuple[str, str]:
        """文字と、実際に使った部品の名前を返す。日本語専用の部品が失敗したら whisper-server へ回す。"""
        name = "?"
        try:
            name = chosen_engine()
            if name != "whisper":
                if time.monotonic() < self.rest_until:
                    log.info("日本語の部品（%s）は少し前に失敗したので、休ませて whisper-server で文字にする", name)
                else:
                    text = self.get(name).transcribe(audio, rate)
                    return asr_ja.tidy(text), name
        except Exception:
            self.rest_until = time.monotonic() + self.FAIL_REST_S
            log.exception("日本語の文字起こし（%s）に失敗したので whisper-server へ回す（%d秒休ませる）",
                          name, self.FAIL_REST_S)
        return transcribe(to_wav(audio, rate)), "whisper"


def save_recording(audio: np.ndarray, rate: int, text: str, engine: str) -> None:
    if KEEP_RECORDINGS <= 0:
        return
    try:
        from math import gcd

        from scipy.signal import resample_poly

        RECORD_DIR.mkdir(exist_ok=True)
        now = time.time()
        stem = RECORD_DIR / (time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + f"-{int(now * 1000) % 1000:03d}")
        g = gcd(16000, rate)
        small = resample_poly(audio, 16000 // g, rate // g).astype(np.float32) if rate != 16000 else audio
        stem.with_suffix(".wav").write_bytes(to_wav(small, 16000))  # 16kHz で残す（48kHz の3分の1の大きさ）
        stem.with_suffix(".txt").write_text(f"{engine}\t{text}\n", encoding="utf-8")
        wavs = sorted(RECORD_DIR.glob("*.wav"))
        for old in wavs[: max(0, len(wavs) - KEEP_RECORDINGS)]:
            old.unlink(missing_ok=True)
            old.with_suffix(".txt").unlink(missing_ok=True)
    except Exception:
        log.exception("録音を残せなかった（入力は続ける）")


class DeadDetector:
    """10ミリ秒の塊ごとに、死んだ音（ほぼゼロ＝zero・前の塊と同じ＝repeat）かを見る。生きていれば空。"""

    def __init__(self) -> None:
        self.recent: collections.deque[np.ndarray] = collections.deque(maxlen=REPEAT_LOOKBACK)

    def kind(self, x: np.ndarray) -> str:
        peak = float(np.abs(x).max()) if x.size else 0.0
        if peak < SILENT_PEAK:
            return "zero"
        same = any(x.size == old.size and float(np.abs(x - old).max()) <= peak * REPEAT_TOL for old in self.recent)
        self.recent.append(x)
        return "repeat" if same else ""


def is_periodic(audio: np.ndarray, rate: int) -> bool:
    """塊の見比べで拾えない繰り返し（長い周期・塊とずれた周期）を、2秒ごとの窓で探す。"""
    n = 2 * rate
    for i in range(0, audio.size - n + 1, n):
        x = audio[i:i + n].astype(np.float64)
        x = x - x.mean()
        e = float((x * x).sum())
        if e <= 0:
            continue
        f = np.fft.rfft(x, 2 * n)
        ac = np.fft.irfft(f * np.conj(f))[: n // 2]
        cum = np.concatenate(([0.0], np.cumsum(x * x)))
        lags = np.arange(n // 2)
        norm = np.sqrt(cum[n - lags] * (cum[n] - cum[lags]))
        # 5ミリ秒より短いずれは普通の音でも似るので見ない
        if float((ac / np.maximum(norm, 1e-20))[rate // 200:].max()) > 0.9999:
            return True
    return False


def is_broken(blocks: list[np.ndarray], rate: int, held: float = 0.0) -> bool:
    """録音が壊れているか（ゼロが続く・同じ音の繰り返し・途中で届かなくなった）。"""
    total = sum(x.size for x in blocks) / rate
    if total <= 0 or (held - total > MISSING_S and total < held * 0.8):
        return True
    det = DeadDetector()
    run = longest = repeat = 0.0
    for x in blocks:
        kind = det.kind(x)
        d = x.size / rate
        run = run + d if kind else 0.0
        longest = max(longest, run)
        repeat += d if kind == "repeat" else 0.0
    if longest >= min(DEAD_RUN_S, total * 0.8) or repeat >= REPEAT_TOTAL_S:
        return True
    return is_periodic(np.concatenate(blocks), rate)


class Mic:
    """開きっぱなしのマイク。押していない間は直前 0.3 秒ぶんだけ持ち、押している間だけ貯める。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stream: sd.InputStream | None = None
        self.name = ""
        self.rate = 48000
        self.ring: collections.deque[np.ndarray] = collections.deque()
        self.ring_max = int(PRE_ROLL_S * 100)
        self.capture: list[np.ndarray] | None = None
        self.last_audio = 0.0  # 最後に音の塊が届いた時刻（中身がゼロでも）
        self.last_sound = 0.0  # 最後に生きた音が届いた時刻
        self.last_open = 0.0
        self.detector = DeadDetector()
        # 加工なしの道（予備）。加工ありの道が凍った・ゼロのときに、話した1回を失わないために並べて録る
        self.raw_stream: sd.InputStream | None = None
        self.raw_rate = 48000
        self.raw_ring: collections.deque[np.ndarray] = collections.deque()
        self.raw_capture: list[np.ndarray] | None = None
        self.raw_error = ""
        self.raw_last_audio = 0.0  # 予備の道に最後に塊が届いた時刻

    def _raw_callback(self, indata: np.ndarray, frames: int, t: object, status: object) -> None:
        x = indata[:, 0].copy()
        self.raw_last_audio = time.monotonic()
        with self.lock:
            if self.raw_capture is not None:
                self.raw_capture.append(x)
            else:
                self.raw_ring.append(x)
                while len(self.raw_ring) > self.ring_max:
                    self.raw_ring.popleft()

    def _open_raw(self, dev: int) -> None:
        """加工なしの道を開く。開けなくても本体（加工ありの道）は続ける。"""
        try:
            settings = sd.WasapiSettings()
            settings._streaminfo.streamOption = 1  # eStreamOptionRaw（sounddevice に引数が無いので直接入れる）
            self.raw_rate = self.rate
            self.raw_stream = sd.InputStream(device=dev, channels=1, samplerate=self.rate,
                                             blocksize=self.rate // 100, callback=self._raw_callback,
                                             extra_settings=settings)
            self.raw_stream.start()
            self.raw_last_audio = time.monotonic()
            self.raw_error = ""
        except Exception as e:
            self._close_raw()
            if str(e) != self.raw_error:  # 同じ失敗を何度も書かない
                log.warning("加工なしの予備の道を開けなかった（予備なしで続ける）: %s", e)
            self.raw_error = str(e)

    def _close_raw(self) -> None:
        if self.raw_stream is not None:
            try:
                self.raw_stream.close()
            except Exception:
                log.exception("予備の道を閉じるときにエラー")
            self.raw_stream = None

    def _callback(self, indata: np.ndarray, frames: int, t: object, status: object) -> None:
        x = indata[:, 0].copy()
        now = time.monotonic()
        self.last_audio = now
        if not self.detector.kind(x):
            self.last_sound = now
        with self.lock:
            if self.capture is not None:
                self.capture.append(x)
            else:
                self.ring.append(x)
                while len(self.ring) > self.ring_max:
                    self.ring.popleft()

    def close(self) -> None:
        self._close_raw()
        if self.stream is not None:
            try:
                self.stream.close()
            except Exception:
                log.exception("マイクを閉じるときにエラー")
            self.stream = None

    def open(self) -> None:
        self.close()
        self.last_open = time.monotonic()
        reload_audio_devices()
        dev = pick_device()
        info = sd.query_devices(dev)
        self.rate = int(info["default_samplerate"])
        with self.lock:
            self.ring.clear()
            self.raw_ring.clear()
        self.stream = sd.InputStream(
            device=dev, channels=1, samplerate=self.rate, blocksize=self.rate // 100, callback=self._callback
        )
        self.stream.start()
        self._open_raw(dev)
        self.name = str(info["name"])
        self.last_audio = time.monotonic()  # last_sound はここで進めない（開き直しただけで「音が戻った」と見なさないため）
        log.info("マイクを開いた: %s（%d Hz・予備の道 %s）", self.name, self.rate, "あり" if self.raw_stream else "なし")

    def silent_for(self, now: float) -> float:
        """生きた音（ゼロでも同じ音の繰り返しでもない）が最後に届いてから（または開いてから）の秒数。"""
        return now - max(self.last_sound, self.last_open)

    def sound_since_open(self) -> bool:
        return self.last_sound > self.last_open

    def repair(self) -> None:
        """共有の道が無音しか出さないとき、いったん独占で開いて閉じ、Windows に道を作り直させてから開き直す。

        11/27 に、独占で一度開いただけで共有の道にも声が戻ったのを確かめた（それまでは開き直してもゼロ）。
        独占の間の音は使わない。独占が断られても（設定で独占を許していない等）そのまま開き直す。
        """
        self.close()
        try:
            dev = pick_device()  # 機器の一覧の読み直しは後の open() がやる
            info = sd.query_devices(dev)
            kick = sd.InputStream(
                device=dev, channels=int(info["max_input_channels"]), samplerate=int(info["default_samplerate"]),
                extra_settings=sd.WasapiSettings(exclusive=True), callback=lambda *_: None,
            )
            try:
                kick.start()
                time.sleep(EXCLUSIVE_KICK_S)
                kick.stop()
            finally:
                kick.close()
            log.info("独占で一度開いて閉じた（%s）", info["name"])
        except Exception:
            log.warning("独占で開けなかった（そのまま開き直す）", exc_info=True)
        self.open()

    def using_preferred(self) -> bool:
        return PREFERRED_MIC in self.name

    def start_capture(self) -> None:
        with self.lock:
            self.capture = list(self.ring)
            self.ring.clear()
            self.raw_capture = list(self.raw_ring)
            self.raw_ring.clear()

    def stop_capture(self, held: float = 0.0) -> tuple[np.ndarray | None, int, str]:
        """録った音・その標本の数・状態を返す。状態は ok（そのまま）／raw（予備の道の音）／dead（両方とも死んでいた）。"""
        with self.lock:
            cap, self.capture = self.capture, None
            raw, self.raw_capture = self.raw_capture, None
        if not cap and not raw and held < MISSING_S:
            return None, self.rate, "ok"
        if cap and not is_broken(cap, self.rate, held):
            return np.concatenate(cap), self.rate, "ok"
        if raw and not is_broken(raw, self.raw_rate, held):
            return np.concatenate(raw), self.raw_rate, "raw"
        return (np.concatenate(cap) if cap else None), self.rate, "dead"


class Hook:
    """Win＋H を横取りして、押した・離したを events へ渡す。"""

    def __init__(self, events: "queue.Queue[str]", accept_injected: bool) -> None:
        self.events = events
        self.accept_injected = accept_injected
        self.holding = False
        self.eaten = 0  # いま横取りしているキー（H か N）
        self.proc = LowLevelKeyboardProc(self._on_key)  # 参照を持ち続けないと消されて落ちる
        self.handle: int | None = None

    def install(self) -> None:
        if self.handle:
            user32.UnhookWindowsHookEx(self.handle)
        self.handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.proc, kernel32.GetModuleHandleW(None), 0)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def _on_key(self, n_code: int, w_param: int, l_param: int) -> int:
        try:
            if n_code == HC_ACTION:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if self.accept_injected or not (kb.flags & LLKHF_INJECTED):
                    if self._handle(int(kb.vkCode), w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)):
                        return 1  # このキーは Windows にもアプリにも渡さない
        except Exception:
            log.exception("キーの横取りでエラー")
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _handle(self, vk: int, down: bool) -> bool:
        if vk == VK_H or (vk == VK_N and (self.eaten == VK_N or OPERATOR_READY)):
            if down:
                if self.eaten:
                    return self.eaten == vk  # 押しっぱなしの繰り返し
                if win_is_down() and not (is_down(VK_CONTROL) or is_down(VK_MENU) or is_down(VK_SHIFT)):
                    self.eaten = vk
                    self.holding = True
                    send_mask_key()
                    self.events.put("start" if vk == VK_H else "start_command")
                    return True
                return False
            if self.eaten == vk:
                self.eaten = 0
                if self.holding:
                    self.holding = False
                    self.events.put("stop")
                return True
            return False
        if vk in (VK_LWIN, VK_RWIN) and not down and self.holding:
            self.holding = False
            self.events.put("stop")  # Win を先に離したときも止める（Win を離す動き自体は通す）
        return False


def control(mic: Mic, events: "queue.Queue[str]", jobs: "queue.Queue[tuple[np.ndarray, int, float, bool]]") -> None:
    held_since: float | None = None
    command = False  # いまの録音が Win＋N（声の操作）か
    next_check = 0.0
    repair_after = 0.0  # この時刻までは、押していない間の作り直しを試さない
    repair_gap = REPAIR_GAP_S
    repair_due: float | None = None  # 予備の音を使った後、この時刻に作り直す
    raw_reopen_after = 0.0  # 予備の道の開き直しは、この時刻までは重ねない
    raw_repair_after = 0.0  # 予備を使った後の作り直しは、この時刻までは重ねない
    idle_repairs = 0  # 音が戻らないまま、押していない間に作り直した回数
    while True:
        try:
            try:
                ev = events.get(timeout=0.15)
            except queue.Empty:
                ev = None
            now = time.monotonic()
            if ev in ("start", "start_command") and held_since is None:
                command = ev == "start_command"
                if mic.stream is None:
                    mic.open()
                mic.start_capture()
                held_since = now
                play(SOUND_ON)
            elif held_since is not None and (
                ev == "stop"
                or now - held_since > MAX_HOLD_S
                or (now - held_since > 0.5 and not win_is_down())  # 離した知らせを取りこぼしても止める
            ):
                held = now - held_since
                audio, rate, state = mic.stop_capture(held)
                held_since = None
                play(SOUND_OFF)
                if held < MIN_HOLD_S or (state != "dead" and (audio is None or audio.size == 0)):
                    log.info("短すぎるので捨てた（%.2f秒）", held)
                else:
                    if state == "dead":
                        # 死んだ音を文字にすると日本語の部品は「うん。」「あっ。」「心の。」を作るので、貼らずに知らせる
                        log.warning("マイクから生きた音が来ていなかった（%.1f秒押した・ゼロか同じ音の繰り返し）ので貼らなかった。"
                                    "Windows の音声の道を作り直す", held)
                        play(SOUND_NO_AUDIO)
                    else:
                        jobs.put((audio, rate, held, command))
                    if state == "raw":
                        # 予備で話せているので、作り直しは押していない間に。戻らなくても毎回はやらない
                        log.warning("加工ありの道の音が壊れていた（ゼロ・繰り返し・途中で止まった）ので、加工なしの予備の音を使った")
                        if now >= raw_repair_after:
                            raw_repair_after = now + REPAIR_GAP_S
                            repair_due = now + RAW_REPAIR_DELAY_S
                    if state == "dead":
                        # 次の見回りを待つと、すぐ押し直した1回も外れるので、その場で作り直す
                        mic.repair()
                        repair_due = None
                        repair_after = time.monotonic() + REPAIR_GAP_S  # 押していない間の作り直しと重ねない
                        next_check = time.monotonic() + SWITCH_CHECK_S
                        continue
            if held_since is None and repair_due is not None and now >= repair_due:
                repair_due = None
                log.warning("Windows の音声の道を作り直す")
                mic.repair()
                repair_after = time.monotonic() + REPAIR_GAP_S
                next_check = time.monotonic() + SWITCH_CHECK_S
                continue
            if held_since is None and now >= next_check:
                next_check = now + SWITCH_CHECK_S
                if mic.stream is not None and mic.sound_since_open() and (idle_repairs or repair_gap != REPAIR_GAP_S):
                    # 開いた後に音が来ていれば元に戻す。次にまた壊れたときに最大30分も待たないよう、待ちも縮める
                    repair_gap = REPAIR_GAP_S
                    idle_repairs = 0
                    repair_after = min(repair_after, now + REPAIR_GAP_S)
                if mic.stream is None:
                    mic.open()
                elif now - mic.last_audio > SILENT_REOPEN_S:
                    log.warning("マイクから音が届かないので開き直す")
                    mic.open()
                elif now - mic.last_open > SWITCH_MIN_GAP_S and (
                        mic.raw_stream is None or now - mic.raw_last_audio > SILENT_REOPEN_S) and now >= raw_reopen_after:
                    raw_reopen_after = now + REPAIR_GAP_S
                    log.warning("予備の道に音が届いていないので開き直す")
                    mic.open()
                elif (mic.silent_for(now) > ZERO_REPAIR_S and now >= repair_after
                      and idle_repairs < IDLE_REPAIR_MAX):
                    idle_repairs += 1
                    log.warning("マイクの音が%.0f秒ずっとゼロか同じ音の繰り返し（%s）。Windows の音声の道を作り直す（%d/%d回目・次は%.0f秒後まで試さない）",
                                mic.silent_for(now), mic.name, idle_repairs, IDLE_REPAIR_MAX, repair_gap)
                    if idle_repairs == IDLE_REPAIR_MAX:
                        log.warning("押していない間の作り直しはここで止める（ミュートやマイクの電源切りでわざと無音の時に"
                                    "何度もマイクを止めないため）。押してゼロなら、その都度作り直す")
                    repair_after = now + repair_gap
                    repair_gap = min(repair_gap * 2, REPAIR_GAP_MAX_S)
                    mic.repair()
                elif preferred_mic_plugged() != mic.using_preferred() and now - mic.last_open > SWITCH_MIN_GAP_S:
                    log.info("TKGOU の挿し抜きを見つけたので切り替える")
                    mic.open()
        except Exception:
            log.exception("録音の制御でエラー（続ける）")
            mic.close()
            time.sleep(2)


def paste_with_retry(text: str) -> None:
    """ほかのアプリがクリップボードを使っていて失敗することがあるので、少し待って1回だけやり直す。"""
    try:
        paste(text)
    except Exception:
        log.warning("貼り付けに失敗したので、0.3秒後にもう一度やる", exc_info=True)
        time.sleep(0.3)
        paste(text)


OPERATOR_READY = (OPERATOR / "voice_operator.py").is_file()


def start_operator() -> None:
    """声の操作の係が動いていなければ起こす。"""
    if not OPERATOR_READY:
        return
    h = kernel32.OpenMutexW(0x00100000, False, OPERATOR_MUTEX)
    if h:
        kernel32.CloseHandle(h)
        return
    subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")), str(OPERATOR / "voice_operator.py")],
                     cwd=str(OPERATOR), creationflags=0x08000000 | 0x00000008, close_fds=True)
    log.info("声の操作の係を起こした")


def send_command(text: str) -> None:
    """文字にした頼み事を、声の操作の係へ渡す（書き終わった物だけが見えるように名前を替えて置く）。"""
    box = OPERATOR / "commands"
    box.mkdir(parents=True, exist_ok=True)
    f = box / f"{time.time_ns()}.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"text": text, "at": time.time()}, ensure_ascii=False), "utf-8")
    os.replace(tmp, f)
    start_operator()


def handle_job(audio: np.ndarray, rate: int, held: float, command: bool, dry_run: bool, engine: JaEngine) -> None:
    t0 = time.time()
    try:
        raw, used = engine.transcribe(audio, rate)
    except Exception:
        log.exception("文字起こしに失敗（日本語の部品も whisper-server も返さなかった）")
        return
    try:
        # 英字の大文字小文字の直しは日本語専用の部品だけ（whisper は英語を自分で正しく書くので、英文の line などを変えない）
        text = clean(asr_ja.apply_rewrites(raw, asr_ja.load_rewrites(REWRITES_PATH), ascii_words=used != "whisper"))
    except Exception:
        log.exception("言い換え.txt を当てられなかった（そのまま使う）")
        text = clean(raw)
    took = time.time() - t0
    peak = float(np.abs(audio).max()) if audio.size else 0.0  # 音の大きさ（後で「マイクが小さい」を見分けるため）
    if held >= SILENCE_WORD_MIN_HOLD_S and text.rstrip("。.!！?？、 ") in SILENCE_WORDS:
        log.info("長く押したのに無音から出る言葉だけだった（%s・%.1f秒押した・音の山%.3f）: %r＝話していないと見なした",
                 used, held, peak, text)
        play(SOUND_NO_AUDIO)
        text = ""
    if not text:
        log.info("捨てた（%s・%.1f秒押した・%.1f秒・音の山%.3f）: %r", used, held, took, peak, raw)
    else:
        log.info("%s（%s・%.1f秒押した・%.1f秒・音の山%.3f）: %s", "声の操作" if command else "入力", used, held, took, peak, text)
        if not dry_run:
            (send_command if command else paste_with_retry)(text)
    if not dry_run:  # 貼り付けを待たせないよう、録音を残すのは後で別の係が行う
        threading.Thread(target=save_recording, args=(audio, rate, raw, used), daemon=True).start()


def worker(jobs: "queue.Queue[tuple[np.ndarray, int, float, bool]]", dry_run: bool, engine: JaEngine) -> None:
    while True:
        audio, rate, held, command = jobs.get()
        try:
            handle_job(audio, rate, held, command, dry_run, engine)
        except Exception:
            # ここで係が終わると、常駐したまま二度と貼り付けなくなる。記録して次の録音を待つ
            log.exception("文字にして貼る途中でエラー（この1回は捨てて続ける）")


_MUTEX: int | None = None


def main() -> None:
    global _MUTEX
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="貼り付けずに記録へ出すだけ")
    p.add_argument("--accept-injected", action="store_true", help="SendInput で送ったキーにも反応する（試験用）")
    args = p.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        handlers=[
            logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=1, encoding="utf-8"),
            *([logging.StreamHandler(sys.stdout)] if sys.stdout else []),
        ],
    )
    _MUTEX = kernel32.CreateMutexW(None, False, MUTEX_NAME + ("-test" if args.accept_injected else ""))
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        log.info("Win＋H の録音はもう動いているので、こちらは終わる")
        return
    events: "queue.Queue[str]" = queue.Queue()
    jobs: "queue.Queue[tuple[np.ndarray, int, float, bool]]" = queue.Queue()
    mic = Mic()
    engine = JaEngine()
    threading.Thread(target=engine.preload, daemon=True).start()  # 初めて押したときに読み込み待ちが出ないように
    threading.Thread(target=control, args=(mic, events, jobs), daemon=True).start()
    threading.Thread(target=worker, args=(jobs, args.dry_run, engine), daemon=True).start()
    if not args.dry_run:
        try:
            start_operator()
        except Exception:
            log.exception("声の操作の係を起こせなかった（Win＋H は使える）")
    hook = Hook(events, args.accept_injected)
    hook.install()
    user32.SetTimer(None, 0, REHOOK_MS, None)
    log.info("Win＋H の録音を始めた%s", "（試験: 貼り付けない）" if args.dry_run else "")
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_TIMER:
            hook.install()
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
