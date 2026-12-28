"""Identify a Windows interactive logon, independent of daemon restarts."""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes


class _WTSInfo(ctypes.Structure):
    # WTSINFOW from wtsapi32.h. Only SessionId and LogonTime are used.
    _fields_ = [
        ("State", wintypes.DWORD),
        ("SessionId", wintypes.DWORD),
        ("Counters", wintypes.DWORD * 6),
        ("WinStationName", wintypes.WCHAR * 32),
        ("Domain", wintypes.WCHAR * 17),
        ("UserName", wintypes.WCHAR * 21),
        ("ConnectTime", ctypes.c_longlong),
        ("DisconnectTime", ctypes.c_longlong),
        ("LastInputTime", ctypes.c_longlong),
        ("LogonTime", ctypes.c_longlong),
        ("CurrentTime", ctypes.c_longlong),
    ]


def windows_logon_id() -> str | None:
    """Return a stable session stamp. Fail closed to manual sync if unavailable."""
    if os.name != "nt":
        return None
    try:
        wts = ctypes.WinDLL("wtsapi32.dll")
        query = wts.WTSQuerySessionInformationW
        query.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                          ctypes.POINTER(ctypes.POINTER(_WTSInfo)), ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.BOOL
        wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        wts.WTSFreeMemory.restype = None
        info = ctypes.POINTER(_WTSInfo)()
        size = wintypes.DWORD()
        # WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION, WTSSessionInfo
        if not query(None, 0xFFFFFFFF, 24, ctypes.byref(info), ctypes.byref(size)):
            return None
        try:
            if info and size.value >= ctypes.sizeof(_WTSInfo) and info.contents.LogonTime > 0:
                return f"{info.contents.SessionId}-{info.contents.LogonTime}"
        finally:
            wts.WTSFreeMemory(info)
    except (OSError, AttributeError):
        return None
    return None
