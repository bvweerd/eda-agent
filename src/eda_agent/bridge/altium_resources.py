# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Stop calling into Altium before it runs out of window handles or memory.

Two resources of the Altium process (X2.EXE) run out over a long session,
and at either limit Altium fails and then crashes, losing unsaved work:

* USER objects (windows, menus), capped per process by Windows at
  ``USERProcessHandleQuota`` (10,000 unless changed). Script forms leak
  them: running a script project creates hidden copies of the forms of
  every script project on the user's menus and never frees them.
* Memory: the script engine leaks a little on every property read of a
  board object, and never gives it back. A large board read many times
  grows Altium by gigabytes.

Both were measured by coffeenmusic/altium-mcp (MIT), whose server checks
them before every call; this is the same idea. Calls are refused while
there is still room to save, and saving is never refused.
"""
from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

#: Refuse this many USER objects before the quota.
USER_OBJECT_RESERVE = 1000
#: Refuse once Altium's private memory passes this share of physical RAM.
MEMORY_SHARE_LIMIT = 0.5
#: How long one reading is trusted. Each costs a few system calls.
CACHE_SECONDS = 10.0

_DEFAULT_QUOTA = 10_000


@dataclass(frozen=True)
class Resources:
    user_objects: int
    quota: int
    private_mb: float
    ram_mb: float


def _quota() -> int:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Windows") as key:
            return int(winreg.QueryValueEx(key, "USERProcessHandleQuota")[0])
    except (OSError, ValueError, ImportError):
        return _DEFAULT_QUOTA


def read(pid: int) -> Resources | None:
    """The resources of process ``pid``, or None when they cannot be read
    (not Windows, no such process, no access)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class MemCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t)]

    class MemStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    kernel32, user32, psapi = ctypes.windll.kernel32, ctypes.windll.user32, ctypes.windll.psapi
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        counters = MemCounters()
        counters.cb = ctypes.sizeof(MemCounters)
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        user_objects = int(user32.GetGuiResources(handle, 1))  # GR_USEROBJECTS
    finally:
        kernel32.CloseHandle(handle)
    status = MemStatus()
    status.dwLength = ctypes.sizeof(MemStatus)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return Resources(user_objects=user_objects, quota=_quota(),
                     private_mb=counters.PrivateUsage / 2 ** 20,
                     ram_mb=status.ullTotalPhys / 2 ** 20)


def problem(r: Resources) -> str | None:
    """Why calling into an Altium with these resources risks a crash."""
    if r.user_objects > r.quota - USER_OBJECT_RESERVE:
        return (f"Altium is using {r.user_objects} of its {r.quota} window handles "
                "and fails, then crashes, near the limit. Ask the user to save "
                "their work in Altium and restart it.")
    if r.ram_mb and r.private_mb > MEMORY_SHARE_LIMIT * r.ram_mb:
        return (f"Altium is using {r.private_mb / 1024:.1f} GB of memory "
                f"({r.ram_mb / 1024:.0f} GB in the machine); its script engine "
                "leaks memory on every call and will run out. Ask the user to "
                "save their work in Altium and restart it.")
    return None


def is_saving(command: str) -> bool:
    """Saving is what the user is asked to do, so it is never refused."""
    return command.rsplit(".", 1)[-1].startswith("save")


_cache: list[tuple[float, str | None]] = []


def limit_problem(pid_of: Callable[[], int | None], now: float | None = None) -> str | None:
    """The reason to refuse a call into Altium, or None. ``pid_of`` names
    the Altium process; it is asked, and the process read, at most once
    every ``CACHE_SECONDS``."""
    now = time.monotonic() if now is None else now
    if _cache and now - _cache[0][0] < CACHE_SECONDS:
        return _cache[0][1]
    pid = pid_of()
    r = read(pid) if pid else None
    reason = problem(r) if r is not None else None
    _cache[:] = [(now, reason)]
    return reason
