"""LocalDive app: one process tree that opens and closes as a unit.

Starts the service (microphone, agent, model) and the UI as children inside a Windows job object
with KILL_ON_JOB_CLOSE. When the UI exits (tray "Çıkış"), when the service dies, or when this
process is killed, every process in the tree is terminated: nothing keeps listening or clicking.
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTEX_NAME = "Local\\LocalDiveApp"
CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
ERROR_ALREADY_EXISTS = 183
log = logging.getLogger("localdive.app")


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _BasicLimit(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def kill_on_close_job() -> int:
    """Put this process in a job that kills every member when its last handle closes."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    info = _ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(wintypes.HANDLE(job), JobObjectExtendedLimitInformation,
                                       ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(k32.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def single_instance() -> int | None:
    """Return a mutex handle, or None when LocalDive is already running."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    handle = k32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle


def is_leftover(cmdline: list[str], exe: str, cwd: str, root: Path = ROOT) -> bool:
    """True for a LocalDive service/UI/model process of this project left over from an older launch."""
    joined = " ".join(cmdline).casefold()
    ours = str(root).casefold()
    if exe and Path(exe).name.casefold() == "llama-server.exe":
        return ours in exe.casefold()
    if any(m in joined for m in ("-m localdive.service", "-m localdive.ui", "-m localdive.app")):
        return ours in joined or (cwd and Path(cwd).resolve() == root.resolve())
    return False


def kill_leftovers() -> int:
    import psutil

    me = psutil.Process()
    skip = {me.pid, *(p.pid for p in me.parents())}
    killed = 0
    for proc in psutil.process_iter(["pid", "cmdline", "exe"]):
        if proc.pid in skip:
            continue
        try:
            cwd = proc.cwd()
        except (psutil.Error, OSError):
            cwd = ""
        try:
            if is_leftover(proc.info["cmdline"] or [], proc.info["exe"] or "", cwd):
                proc.kill()
                killed += 1
        except (psutil.Error, OSError):
            pass
    return killed


def _python(windowless: bool) -> str:
    scripts = ROOT / ".venv" / "Scripts"
    exe = scripts / ("pythonw.exe" if windowless else "python.exe")
    return str(exe if exe.exists() else sys.executable)


def _message(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "LocalDive", 0x40)


def main() -> int:
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(filename=str(ROOT / "logs" / "app.log"), level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    mutex = single_instance()
    if mutex is None:
        _message("LocalDive zaten açık. Kapatmak için tepsideki LocalDive simgesine sağ tıklayıp Çıkış'ı seç.")
        return 0
    job = kill_on_close_job()
    killed = kill_leftovers()
    if killed:
        log.info("killed %d leftover processes", killed)
        time.sleep(1.0)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    service = subprocess.Popen([_python(True), "-m", "localdive.service"], cwd=ROOT, env=env,
                               creationflags=CREATE_NO_WINDOW)
    ui = subprocess.Popen([_python(True), "-m", "localdive.ui"], cwd=ROOT, env=env, creationflags=CREATE_NO_WINDOW)
    log.info("started service pid=%s ui pid=%s", service.pid, ui.pid)
    try:
        while True:
            if ui.poll() is not None:
                log.info("ui exited (%s); closing LocalDive", ui.returncode)
                break
            if service.poll() is not None:
                log.error("service exited (%s); closing LocalDive", service.returncode)
                _message("LocalDive servisi beklenmedik biçimde kapandı. Ayrıntılar: logs\\service.log")
                break
            time.sleep(0.5)
    finally:
        # Closing the last job handle terminates every process in the tree, this one included.
        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(job))
    return 0


if __name__ == "__main__":
    sys.exit(main())
