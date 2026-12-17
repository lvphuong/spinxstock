"""OS-specific process tweaks.

Windows 11 puts background processes (the sidecar runs without a window) under EcoQoS: they are
scheduled on efficiency cores at low clock. Measured on a scanned BCTC page, OCR took ~7-30 s per
page throttled versus ~1.5 s unthrottled, so the sidecar opts out at startup.

Windows' asyncio (proactor) can also leave ``Server.wait_closed()`` waiting forever, which hangs
uvicorn's shutdown; see :func:`patch_proactor_connection_lost`.
"""

from __future__ import annotations

import inspect
import sys
from typing import Any

import structlog

log = structlog.get_logger(__name__)

_PROCESS_POWER_THROTTLING = 4  # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
_THROTTLING_CURRENT_VERSION = 1
_THROTTLING_EXECUTION_SPEED = 0x1


def disable_power_throttling() -> bool:
    """Ask Windows not to throttle this process. Returns True if the setting was applied."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class _PowerThrottlingState(ctypes.Structure):
        _fields_ = (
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


def patch_proactor_connection_lost() -> bool:
    """Work around a CPython bug that made the sidecar ignore a graceful shutdown on Windows.

    ``_ProactorBasePipeTransport._call_connection_lost`` calls ``sock.shutdown()`` before it
    detaches the transport from its server. When the peer has just reset the connection (the
    Rust client exiting while uvicorn closes its keep-alive connection), ``shutdown()`` raises
    ``ConnectionResetError`` (WinError 10054) and the detach is skipped. Since Python 3.12,
    ``Server.wait_closed()`` waits for every connection to detach, so uvicorn stopped after
    "Shutting down" and Rust killed the sidecar when its grace period ran out.

    The wrapper finishes the cleanup the standard library skipped. It changes nothing when
    ``shutdown()`` succeeds. Returns True once the patch is installed (Windows only).
    """
    if sys.platform != "win32":
        return False
    import asyncio.base_events
    import asyncio.proactor_events

    transport_cls: Any = asyncio.proactor_events._ProactorBasePipeTransport
    server_cls: Any = asyncio.base_events.Server
    original = transport_cls._call_connection_lost
    if getattr(original, "_spinx_patched", False):
        return True
    # Server._detach() takes no argument up to 3.12 and the transport from 3.13 on.
    detach_takes_transport = len(inspect.signature(server_cls._detach).parameters) > 1

    def _call_connection_lost(self: Any, exc: BaseException | None) -> None:
        try:
            original(self, exc)
        except OSError as err:
            if self._called_connection_lost:
                raise  # cleanup completed; the error came from the protocol callback
            log.debug("connection_reset_on_close", error=str(err))
            if self._sock is not None:
                self._sock.close()
                self._sock = None
            server = self._server
            if server is not None:
                if detach_takes_transport:
                    server._detach(self)
                else:
                    server._detach()
                self._server = None
            self._called_connection_lost = True

    _call_connection_lost._spinx_patched = True  # type: ignore[attr-defined]
    transport_cls._call_connection_lost = _call_connection_lost
    return True
