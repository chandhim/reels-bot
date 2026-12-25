"""Process helpers: is a PID alive, and stop a process together with its children."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
KILL_TIMEOUT_S = 15
# Pass as creationflags to every helper program. The Studio has no console, so without it Windows opens a visible
# window per program, and closing that window kills the program halfway (FFmpeg: "received signal 15").
NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def pid_alive(pid: int) -> bool:
    """True if the process exists. Never signals it: on Windows os.kill(pid, 0) would terminate it."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def kill_pid_tree(pid: int) -> None:
    """Stop a process and everything it launched. Outside Windows it must lead its own process group."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=KILL_TIMEOUT_S,
                check=False,
                creationflags=NO_WINDOW,
            )
    else:
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGTERM)


def kill_tree(proc: subprocess.Popen[str]) -> None:
    """Stop a process we started (with start_new_session=True) and everything it launched (FFmpeg, Node, Chromium)."""
    if proc.poll() is not None:
        return
    kill_pid_tree(proc.pid)
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.terminate()
