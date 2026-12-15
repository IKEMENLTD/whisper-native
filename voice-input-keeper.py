"""音声入力（Whispering＋手元の whisper-server）を、PC 起動直後から常にショートカットで使える状態に保つ見張り役。

- whisper-server（127.0.0.1:8178）が動いていなければ起こす。
- Win＋H を押している間だけ録音する mic-button/ptt_win_h.py が動いていなければ起こす。
- Whispering が動いていなければ起こし、窓を隠して右下の通知領域のアイコンだけにする。
  Whispering は窓の×で閉じるとアプリごと終わる作りなので、終わったら数秒で起こし直す。
- 窓を出したいときは右下のアイコンを右クリック →「Show Window」。

止めたいときは同じフォルダの stop-voice-input.cmd、また動かすときは start-voice-input.vbs。
PC 起動時は HKCU の Run（値の名前 VoiceInput）から pythonw で動く。
"""
from __future__ import annotations

import ctypes
import logging
import logging.handlers
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER_CMD = HERE / "start-server.cmd"
PTT_SCRIPT = HERE / "mic-button" / "ptt_win_h.py"
PTT_MUTEX = "Local\\voice-input-ptt"  # ptt_win_h.py が動いている間だけある目印
PYTHONW = Path(sys.executable).with_name("pythonw.exe")
WHISPERING = Path(os.environ["LOCALAPPDATA"]) / "Whispering" / "whispering.exe"
LOG_PATH = HERE / "voice-input-keeper.log"

SERVER_EXE_NAME = "whisper-server.exe"
WHISPERING_EXE_NAME = "whispering.exe"
WINDOW_TITLE = "Whispering"

CHECK_EVERY_S = 5  # 見回りの間隔
RESTART_BACKOFF_S = 30  # 起こした直後に落ちても、この間は起こし直さない（連打で記録が埋まるのを防ぐ）
WINDOW_WAIT_S = 90  # 起こしてから窓が出るまで待つ上限
REHIDE_FOR_S = 20  # 起こした直後に画面側が窓を出し直したら、この間だけ隠し直す

MUTEX_NAME = "Local\\voice-input-keeper"
ERROR_ALREADY_EXISTS = 183
SYNCHRONIZE = 0x00100000
CREATE_NO_WINDOW = 0x08000000
SW_HIDE = 0
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

log = logging.getLogger("voice_input_keeper")


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenMutexW.restype = wintypes.HANDLE
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]


def pids_of(exe_name: str) -> set[int]:
    """その名前の実行ファイルで動いているプロセス ID の集合（大文字小文字は区別しない）。"""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot に失敗")
    found: set[int] = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == exe_name.lower():
                found.add(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return found


def visible_main_windows(pids: set[int]) -> list[int]:
    """そのプロセスが持つ、見えている「Whispering」という題の窓。"""
    found: list[int] = []

    def on_window(hwnd: int, _lparam: int) -> bool:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == WINDOW_TITLE:
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(on_window), 0)
    return found


def start_server() -> None:
    # start-server.cmd が出力を server.log へ書く。黒い窓は出さない。
    subprocess.Popen(
        ["cmd.exe", "/c", str(SERVER_CMD)],
        cwd=str(HERE),
        creationflags=CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def mutex_exists(name: str) -> bool:
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


def start_ptt() -> None:
    subprocess.Popen(
        [str(PYTHONW), str(PTT_SCRIPT)],
        cwd=str(PTT_SCRIPT.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def start_whispering_hidden() -> None:
    proc = subprocess.Popen(
        [str(WHISPERING)],
        cwd=str(WHISPERING.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    log.info("Whispering を起こした（pid %d）", proc.pid)
    deadline = time.monotonic() + WINDOW_WAIT_S
    hidden_at: float | None = None
    while time.monotonic() < deadline:
        pids = pids_of(WHISPERING_EXE_NAME)
        if not pids:
            log.warning("Whispering が窓を出す前に終わった")
            return
        windows = visible_main_windows(pids)
        for hwnd in windows:
            user32.ShowWindow(hwnd, SW_HIDE)
        if windows:
            if hidden_at is None:
                hidden_at = time.monotonic()
                log.info("窓を隠した（右下のアイコンから出せる）")
            else:
                log.info("画面側が窓を出し直したので隠し直した")
        if hidden_at is not None and time.monotonic() - hidden_at >= REHIDE_FOR_S:
            return
        time.sleep(0.3)
    if hidden_at is None:
        log.warning("%d 秒待っても Whispering の窓が見つからなかった", WINDOW_WAIT_S)


def already_running() -> bool:
    # 同じ見張り役が二重に動かないように、名前つきの目印を取る（プロセスが終わるまで持ち続ける）。
    global _MUTEX
    _MUTEX = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    return ctypes.get_last_error() == ERROR_ALREADY_EXISTS


_MUTEX: int | None = None


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        handlers=[
            logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=200_000, backupCount=1, encoding="utf-8"),
            *([logging.StreamHandler(sys.stdout)] if sys.stdout else []),
        ],
    )
    if already_running():
        log.info("見張り役はもう動いているので、こちらは終わる")
        return
    log.info("見張り役を始めた")
    last_server_start = last_app_start = last_ptt_start = -RESTART_BACKOFF_S
    while True:
        try:
            now = time.monotonic()
            if not pids_of(SERVER_EXE_NAME) and now - last_server_start >= RESTART_BACKOFF_S:
                log.info("whisper-server が動いていないので起こす")
                start_server()
                last_server_start = now
            if not mutex_exists(PTT_MUTEX) and now - last_ptt_start >= RESTART_BACKOFF_S:
                log.info("Win＋H の録音が動いていないので起こす")
                start_ptt()
                last_ptt_start = now
            if not pids_of(WHISPERING_EXE_NAME) and now - last_app_start >= RESTART_BACKOFF_S:
                last_app_start = now
                start_whispering_hidden()
        except Exception:
            log.exception("見回り中にエラー（続ける）")
        time.sleep(CHECK_EVERY_S)


if __name__ == "__main__":
    main()
