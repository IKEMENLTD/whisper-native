"""日本語専用の文字起こし（sherpa-onnx のモデル）を、このパソコンの中だけで呼ぶ。

asr-worker.exe（ARM64 ネイティブ）を子プロセスとして1つ起動したままにし、
標準入出力で音を渡して文字を受け取る。ネットワークの口は開けない。

使い方:
    w = AsrWorker(_parakeet())
    text = w.transcribe(samples_float32, 48000)
"""
from __future__ import annotations

import logging
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
WORKER_EXE = ROOT / "asr-worker" / "bin" / "asr-worker.exe"
MODELS = ROOT / "engines" / "models"
WORKER_LOG = Path(__file__).resolve().parent / "asr_worker.log"
CREATE_NO_WINDOW = 0x08000000

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Preset:
    name: str
    args: tuple[str, ...]


def _parakeet() -> Preset:
    m = MODELS / "sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-35000-int8"
    return Preset("parakeet", (f"tokens={m / 'tokens.txt'}", f"nemo_ctc={m / 'model.int8.onnx'}"))


def _zipformer(hotwords_file: Path | None = None) -> Preset:
    m = MODELS / "sherpa-onnx-zipformer-ja-reazonspeech-2024-08-01"
    args = [f"tokens={m / 'tokens.txt'}", f"encoder={m / 'encoder-epoch-99-avg-1.int8.onnx'}",
            f"decoder={m / 'decoder-epoch-99-avg-1.onnx'}", f"joiner={m / 'joiner-epoch-99-avg-1.int8.onnx'}"]
    if hotwords_file:
        args += ["decoding=modified_beam_search", f"hotwords_file={hotwords_file}", "hotwords_score=2.0"]
    return Preset("zipformer", tuple(args))


def _qwen3(hotwords: str = "") -> Preset:
    m = next(iter(sorted(MODELS.glob("sherpa-onnx-qwen3-asr-*"))), MODELS / "sherpa-onnx-qwen3-asr-0.6B-int8")
    args = [f"qwen3_conv={m / 'conv_frontend.onnx'}", f"qwen3_encoder={m / 'encoder.int8.onnx'}",
            f"qwen3_decoder={m / 'decoder.int8.onnx'}", f"qwen3_tokenizer={m / 'tokenizer'}"]
    if hotwords:
        args.append(f"qwen3_hotwords={hotwords}")
    return Preset("qwen3", tuple(args))


PRESETS = {"parakeet": _parakeet, "zipformer": _zipformer, "qwen3": _qwen3}


def read_text_any(path: Path) -> str | None:
    """メモ帳・PowerShell など、どの書き方で保存されても読む（UTF-8／UTF-16／Shift_JIS）。無ければ None。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    encodings = ["utf-16"] if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ["utf-8-sig", "cp932"]
    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


class AsrWorker:
    """asr-worker.exe を1つ持ち、落ちていたら次の呼び出しで起こし直す。"""

    LOCK_WAIT_S = 8.0  # 読み込み中などで手が空かないとき、この秒数で諦めて呼び出し元へ返す（whisper へ回す）

    def __init__(self, preset: Preset, threads: int = 4, load_timeout_s: float = 30.0) -> None:
        self.preset = preset
        self.threads = threads
        self.load_timeout_s = load_timeout_s
        self.proc: subprocess.Popen[bytes] | None = None
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.lock = threading.RLock()  # close() は transcribe() の中からも呼ぶので、同じ係なら入り直せる鍵

    @staticmethod
    def _reader(proc: subprocess.Popen[bytes], lines: "queue.Queue[str | None]") -> None:
        # 受け取り口はプロセスごとに固定する（前のプロセスの終わりの知らせが、次のプロセスの口に混ざらないように）
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                lines.put(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        lines.put(None)

    def _start(self) -> None:
        self.lines = queue.Queue()
        try:
            too_big = WORKER_LOG.stat().st_size > 1_000_000
        except OSError:
            too_big = False
        err = WORKER_LOG.open("wb" if too_big else "ab")  # 記録が大きくなりすぎたら消して書き直す
        try:
            self.proc = subprocess.Popen(
                [str(WORKER_EXE), f"threads={self.threads}", *self.preset.args],
                cwd=str(WORKER_EXE.parent), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                creationflags=CREATE_NO_WINDOW,
            )
        finally:
            err.close()
        threading.Thread(target=self._reader, args=(self.proc, self.lines), daemon=True).start()
        t0 = time.monotonic()
        line = self._next_line(self.load_timeout_s)
        if line != "READY":
            self.close()
            raise RuntimeError(f"asr-worker が起動しなかった（{self.preset.name}）: {line!r}")
        log.info("日本語の文字起こし（%s）を読み込んだ（%.1f秒）", self.preset.name, time.monotonic() - t0)

    def _next_line(self, timeout: float) -> str | None:
        try:
            return self.lines.get(timeout=timeout)
        except queue.Empty:
            return None

    def _acquire(self) -> None:
        if not self.lock.acquire(timeout=self.LOCK_WAIT_S):
            raise TimeoutError(f"asr-worker の手が空かない（{self.LOCK_WAIT_S:.0f}秒待った）")

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def ensure_started(self) -> None:
        self._acquire()
        try:
            if not self.alive():
                self._start()
        finally:
            self.lock.release()

    def transcribe(self, samples: np.ndarray, rate: int, timeout_s: float = 60.0) -> str:
        data = np.ascontiguousarray(samples, dtype=np.float32)
        self._acquire()
        try:
            if not self.alive():
                self._start()
            proc = self.proc
            assert proc is not None and proc.stdin is not None
            header = np.array([rate, data.size], dtype="<i4").tobytes()
            try:
                proc.stdin.write(header + data.astype("<f4").tobytes())
                proc.stdin.flush()
            except (OSError, ValueError):
                self.close()
                raise
            line = self._next_line(timeout_s)
            if line is None:
                self.close()
                raise RuntimeError("asr-worker から返事が無い（止めて次回起こし直す）")
            return line.strip()
        finally:
            self.lock.release()

    def close(self) -> None:
        got = self.lock.acquire(timeout=10)  # 使っている途中の係がいれば、終わるのを少し待つ
        try:
            p, self.proc = self.proc, None
        finally:
            if got:
                self.lock.release()
        if p is None:
            return
        try:
            if p.poll() is None and p.stdin:
                p.stdin.write(np.array([0, -1], dtype="<i4").tobytes())
                p.stdin.flush()
                p.wait(timeout=3)
        except Exception:
            pass
        if p.poll() is None:
            p.kill()
            try:
                p.wait(timeout=3)
            except Exception:
                pass
        for f in (p.stdin, p.stdout):
            try:
                if f:
                    f.close()
            except Exception:
                pass


# ---- 書き起こしの後の整え ----

# 英字の言葉。前後が英数字・_・/・. の続きなら1語と見なさない（api_key、/line、example.com の中は変えない）
ASCII_WORD = re.compile(r"(?<![A-Za-z0-9_/.])[A-Za-z][A-Za-z0-9+#]*(?![A-Za-z0-9_/]|\.[A-Za-z0-9])")
ASCII_KEY = re.compile(r"[A-Za-z][A-Za-z0-9+#]*")
URL = re.compile(r"https?://\S+")


def load_rewrites(path: Path) -> list[tuple[str, str]]:
    """「左→右」を1行1組で書いたファイル。# で始まる行は無視。"""
    pairs: list[tuple[str, str]] = []
    text = read_text_any(path)
    if text is None:
        return pairs
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        for sep in ("→", "->", "\t"):
            if sep in s:
                left, right = s.split(sep, 1)
                if left.strip():
                    pairs.append((left.strip(), right.strip()))
                break
    pairs.sort(key=lambda p: len(p[0]), reverse=True)  # 長い言葉から先に置き換える
    return pairs


def apply_rewrites(text: str, pairs: list[tuple[str, str]], ascii_words: bool = True) -> str:
    """言い換えを当てる。URL の中は変えない。ascii_words=False なら英字の組（大文字小文字の直し）は当てない。"""
    ascii_pairs = {left.lower(): right for left, right in pairs if ASCII_KEY.fullmatch(left)}
    other = [(left, right) for left, right in pairs if not ASCII_KEY.fullmatch(left)]

    def fix(part: str) -> str:
        for left, right in other:
            part = part.replace(left, right)
        if ascii_words and ascii_pairs:
            # 英字の言葉は単語ごとに見て、大文字小文字を問わず置き換える（「llm」→「LLM」など）
            part = ASCII_WORD.sub(lambda m: ascii_pairs.get(m.group(0).lower(), m.group(0)), part)
        return part

    out: list[str] = []
    pos = 0
    for m in URL.finditer(text):
        out.append(fix(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(fix(text[pos:]))
    return "".join(out)


def tidy(text: str) -> str:
    """句読点の無いモデル向け：文の終わりに「。」を付け、余分な空白を詰める。"""
    t = " ".join(text.split())
    t = re.sub(r"(?<=[^\x00-\x7F]) (?=[^\x00-\x7F])", "", t)  # 日本語どうしの間の空白は消す
    if t and t[-1] not in "。．.!！?？、」』)）":
        t += "。"
    return t
