"""Installing iCUE and its HS80 support package without any window.

Measured on this machine (2026-12-19):
- `winget install Corsair.iCUE.5` runs iCUE's installer in silent mode. The installer picks the
  device packages from what it finds plugged in, so the headset must be on; otherwise the
  "dev-hs80" package (HS80 support: audio driver, equalizer, voice prompts) is left out.
- iCUE's package manager (cuepkg.exe) tells without administrator rights whether a package is
  installed (`search`), and installs one with administrator rights (`install dev-hs80`).
- iCUE's own uninstaller cannot run silently (with --quiet it always installs), so this module
  does not uninstall anything.
"""

import ctypes
import json
import logging
import shutil
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from .icue import ICUE_EXE

log = logging.getLogger(__name__)

WINGET_ID = "Corsair.iCUE.5"
HS80_PACKAGE = "dev-hs80"
NO_WINDOW = subprocess.CREATE_NO_WINDOW


def installed() -> bool:
    return ICUE_EXE.exists()


def _cuepkg():
    found = sorted(ICUE_EXE.parent.glob("cuepkg*/cuepkg.exe"))
    return found[-1] if found else None


def hs80_package_installed():
    """True / False, or None if it cannot be told."""
    tool = _cuepkg()
    if not tool:
        return None
    try:
        out = subprocess.run([str(tool), "--installdir", str(ICUE_EXE.parent), "--format", "json",
                              "search", HS80_PACKAGE], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=60,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        log.exception("cuepkg search")
        return None
    for line in out.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if data.get("data", {}).get("title") == HS80_PACKAGE:
            for row in data["data"].get("table", []):
                if row.get("key") == "Is installed":
                    return row.get("value") == "Yes"
    return None


def winget_available() -> bool:
    return shutil.which("winget") is not None


MAIN_INSTALLER_LOGS = Path(r"C:\ProgramData\Corsair\Logs\iCUE5 Main Installer")
# what the main installer writes, in order (measured 2026-12-19), and our phase for it
_PHASES = (("Start stage 1 device detection", "setup.phase_detect"),
           ("Packages to install:", "setup.phase_install"),
           ("Packages installed successfully", "setup.phase_finishing"))


def _process_running(name: str) -> bool:
    from .icue import _ProcessEntry
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    if snap in (None, wintypes.HANDLE(-1).value):
        return False
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == name:
                return True
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return False


def _installer_phase(since: float):
    try:
        logs = [f for f in MAIN_INSTALLER_LOGS.glob("*.log") if f.stat().st_mtime >= since]
        if not logs:
            return None
        text = max(logs, key=lambda f: f.stat().st_mtime).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    phase = None
    for marker, key in _PHASES:
        if marker in text:
            phase = key
    return phase


def install_icue(report) -> bool:
    """winget downloads iCUE's small first installer, which hands over to the main installer
    (icue-installer.exe) and exits: winget is done after ~45 s while the main installer keeps
    working for a minute or more (measured). So we wait for the main installer too.
    report(phase_key) is called on every new phase."""
    started = time.time()
    report("setup.downloading")
    try:
        proc = subprocess.run(["winget", "install", "--id", WINGET_ID, "--exact", "--silent",
                               "--accept-package-agreements", "--accept-source-agreements",
                               "--disable-interactivity"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=1800, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        log.exception("winget install")
        return False
    log.info("winget install: exit %s\n%s", proc.returncode, proc.stdout[-2000:])
    phase, seen_installer, end = None, False, time.time() + 1800
    while time.time() < end:
        running = _process_running("icue-installer.exe") or _process_running("cuepkg.exe")
        seen_installer |= running
        now = _installer_phase(started)
        if now and now != phase:
            phase = now
            report(phase)
        if not running and (seen_installer or time.time() - started > 120 or installed()):
            break
        time.sleep(2)
    log.info("main installer finished; iCUE installed: %s", installed())
    return installed()


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR),
                ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def _run_elevated(exe, params, timeout=1800):
    """Run as administrator (Windows asks), hidden, and wait. Exit code, or None if refused."""
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb, info.lpFile, info.lpParameters, info.nShow = "runas", str(exe), params, 0
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        return None
    kernel32 = ctypes.windll.kernel32
    kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000))
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(info.hProcess)
    return code.value


def install_hs80_package(report) -> bool:
    tool = _cuepkg()
    if not tool:
        return False
    report("setup.package")
    params = f'--installdir "{ICUE_EXE.parent}" --format plain install {HS80_PACKAGE}'
    code = _run_elevated(tool, params)
    log.info("cuepkg install %s: exit %s", HS80_PACKAGE, code)
    if code is None:
        report("setup.refused")
        return False
    time.sleep(2)
    return bool(hs80_package_installed())


def setup(report) -> str:
    """Everything that is missing. Returns "ok", "restart" (a driver came with it), or "failed"."""
    if not installed():
        if not winget_available():
            report("setup.no_winget")
            return "failed"
        if not install_icue(report):
            report("setup.icue_failed")
            return "failed"
        report("setup.icue_done")
        fresh = True
    else:
        fresh = False
    state = hs80_package_installed()
    if state is False:
        if not install_hs80_package(report):
            report("setup.package_failed")
            return "failed"
        fresh = True
    return "restart" if fresh else "ok"  # the HS80 package brings the Corsair audio driver


def _winget(*args, timeout=120):
    return subprocess.run(["winget", *args, "--accept-source-agreements", "--disable-interactivity"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, creationflags=NO_WINDOW)


def update_available():
    """(installed, available) versions per winget; available is None when up to date.
    Raises OSError / TimeoutExpired if winget cannot be asked."""
    out = _winget("list", "--id", WINGET_ID, "--exact").stdout
    for line in out.splitlines():
        if WINGET_ID in line:
            fields = line.split(WINGET_ID, 1)[1].split()
            # columns after the id: Version [Available] Source
            if len(fields) >= 3:
                return fields[0], fields[1]
            return (fields[0] if fields else None), None
    return None, None


def upgrade_icue(report) -> bool:
    """winget runs iCUE's installer silently; it stops and restarts iCUE itself."""
    report("update.installing")
    try:
        proc = _winget("upgrade", "--id", WINGET_ID, "--exact", "--silent",
                       "--accept-package-agreements", timeout=1800)
    except (OSError, subprocess.TimeoutExpired):
        log.exception("winget upgrade")
        return False
    log.info("winget upgrade: exit %s\n%s", proc.returncode, proc.stdout[-2000:])
    return proc.returncode == 0
