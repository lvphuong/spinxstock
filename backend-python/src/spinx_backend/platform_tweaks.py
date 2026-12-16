"""OS-specific process tweaks.

Windows 11 puts background processes (the sidecar runs without a window) under EcoQoS: they are
scheduled on efficiency cores at low clock. Measured on a scanned BCTC page, OCR took ~7-30 s per
page throttled versus ~1.5 s unthrottled, so the sidecar opts out at startup.
"""

from __future__ import annotations

import sys

import structlog

log = structlog.get_logger(__name__)

_PROCESS_POWER_THROTTLING = 4  # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
_THROTTLING_CURRENT_VERSION = 1
_THROTTLING_EXECUTION_SPEED = 0x1


def disable_power_throttling() -> bool:
    """Ask Windows not to throttle this process. Returns True if the setting was applied."""
    if sys.platform != "win32":
        return False
    import ctypes  # noqa: PLC0415 - Windows-only
    from ctypes import wintypes  # noqa: PLC0415

    class _PowerThrottlingState(ctypes.Structure):
        _fields_ = (  # noqa: RUF012 - ctypes API
            ("Version", wintypes.ULONG),
            ("ControlMask", wintypes.ULONG),
            ("StateMask", wintypes.ULONG),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetProcessInformation.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel32.SetProcessInformation.restype = wintypes.BOOL
    # ControlMask selects the policy; StateMask 0 means "do not throttle".
    state = _PowerThrottlingState(_THROTTLING_CURRENT_VERSION, _THROTTLING_EXECUTION_SPEED, 0)
    ok = bool(
        kernel32.SetProcessInformation(
            kernel32.GetCurrentProcess(),
            _PROCESS_POWER_THROTTLING,
            ctypes.byref(state),
            ctypes.sizeof(state),
        )
    )
    if ok:
        log.info("power_throttling_disabled")
    else:
        log.warning("power_throttling_not_disabled", winerror=ctypes.get_last_error())
    return ok
