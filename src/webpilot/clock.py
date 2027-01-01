"""A clock that stops while the computer sleeps.

Run limits (`max_seconds`) and durations should measure time the machine was awake: a laptop that
sleeps for five hours in the middle of a slow local-model run should not fail the run. On Linux and
macOS `time.monotonic()` already excludes suspend; on Windows it does not (GetTickCount64 keeps
counting), so there we use QueryUnbiasedInterruptTime, which excludes sleep and hibernation.
"""

from __future__ import annotations

import sys
import time


def _windows_awake_clock():
    import ctypes
    from ctypes import wintypes

    fn = ctypes.windll.kernel32.QueryUnbiasedInterruptTime
    fn.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    fn.restype = wintypes.BOOL
    value = ctypes.c_ulonglong()

    def now() -> float:
        if not fn(ctypes.byref(value)):
            return time.monotonic()
        return value.value / 10_000_000  # 100 ns units

    now()  # fail here, at import, rather than mid-run
    return now


def _make() -> "callable":
    if sys.platform == "win32":
        try:
            return _windows_awake_clock()
        except Exception:
            pass
    return time.monotonic


awake_time = _make()
