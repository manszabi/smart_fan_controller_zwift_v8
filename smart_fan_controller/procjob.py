"""Ties a child process to the lifetime of this one (Windows Job Object).

The ``zwift_api_polling`` helper is terminated by the graceful shutdown.
When the main program crashes or is killed from the Task Manager that code
never runs: the helper kept polling the Zwift API, and a restarted main
program launched a second one next to it.

A job with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` moves the cleanup to the
kernel: Windows terminates every process in the job once the last handle
to it is closed, and process exit – however it happens – closes it.

Only the helper goes into the job, never this process itself: everything
launched later would inherit the membership, so ZwiftLauncher / ZwiftApp
would be killed along with the fan controller.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
from typing import Any

logger = logging.getLogger("zwift_fan_controller_new")

__all__ = ["kill_with_parent"]

# winnt.h constants
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

# The job handle is deliberately never closed: closing it kills the members.
_job: int | None = None
_job_lock = threading.Lock()


def _kernel32() -> Any:
    """kernel32 with the argument types of the job functions declared."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
    ]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def _create_job(k32: Any) -> int:
    """Create the kill-on-close job; raises OSError on failure."""
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        # JOBOBJECT_BASIC_LIMIT_INFORMATION; SIZE_T / ULONG_PTR → c_size_t
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION; IoInfo is IO_COUNTERS
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    # No security attributes: the handle is not inheritable, so a child
    # cannot keep the job alive after this process is gone.
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")  # type: ignore[attr-defined]
    info = ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(
        job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info), ctypes.sizeof(info),
    ):
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        k32.CloseHandle(job)
        raise OSError(error, "SetInformationJobObject failed")
    return int(job)


def kill_with_parent(proc: subprocess.Popen[Any]) -> bool:
    """Have Windows terminate *proc* when this process ends, in any way.

    Returns:
        True when the protection is active. False on other platforms and
        on failure – the child runs on either way, only without it.
    """
    global _job

    if sys.platform != "win32":
        return False
    try:
        import ctypes

        k32 = _kernel32()
        with _job_lock:
            if _job is None:
                _job = _create_job(k32)
        if not k32.AssignProcessToJobObject(_job, int(proc._handle)):  # type: ignore[attr-defined]
            raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")
        return True
    except Exception as exc:
        logger.warning(
            "Az alfolyamat (PID: %s) nem köthető a főprogramhoz: %s", proc.pid, exc
        )
        return False
