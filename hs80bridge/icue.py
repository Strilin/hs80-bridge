"""Working together with iCUE, through the interfaces it offers to other programs.

- iCUE's automation interface (version 2), a local named pipe used by e.g. Stream Deck plugins:
  every message is a 4-byte big-endian length followed by UTF-8 JSON
  {"method", "context", "params"}; the handshake wants a number as context, every later call a string.
- The equalizer presets are stored by iCUE as XML in %APPDATA%\\Corsair\\CUE5\\eq_presets; we only read it.
"""

import ctypes
import json
import logging
import os
import struct
import time
import xml.etree.ElementTree as ET
from ctypes import wintypes
from pathlib import Path

import pywintypes
import win32file
import win32pipe

log = logging.getLogger(__name__)

PIPE = r"\\.\pipe\corsair_automation_sdk_v2"
CLIENT_ID = "hs80-bridge"
PRESETS_FILE = Path(os.environ.get("APPDATA", "")) / "Corsair" / "CUE5" / "eq_presets" / \
    "unlimitedequalizerpresets.cuelibrary"
BANDS = ("32", "64", "125", "250", "500", "1k", "2k", "4k", "8k", "16k")


# --- is iCUE running? ----------------------------------------------------------------------
class _ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def is_running() -> bool:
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
            if entry.szExeFile.lower() == "icue.exe":
                return True
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return False


# --- automation interface ------------------------------------------------------------------
class SdkError(Exception):
    pass


class Automation:
    """One short connection per call keeps it simple and survives iCUE restarts."""

    def call(self, method: str, params: dict | None = None):
        try:
            handle = win32file.CreateFile(PIPE, win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                                          0, None, win32file.OPEN_EXISTING, 0, None)
        except pywintypes.error as e:
            raise SdkError(f"pipe not available: {e}") from None
        try:
            win32pipe.SetNamedPipeHandleState(handle, win32pipe.PIPE_READMODE_BYTE, None, None)
            self._send(handle, {"method": "com.corsair.icue.handshake", "context": 1,
                                "params": {"clientId": CLIENT_ID, "version": 1}})
            self._receive(handle)
            self._send(handle, {"method": method, "context": "2", "params": params or {}})
            reply = self._receive(handle)
        finally:
            handle.Close()
        if "error" in reply:
            raise SdkError(f"{method}: {reply['error']}")
        return reply.get("data")

    @staticmethod
    def _send(handle, obj):
        body = json.dumps(obj).encode("utf-8")
        win32file.WriteFile(handle, struct.pack(">I", len(body)) + body)

    @staticmethod
    def _receive(handle, timeout=3.0):
        data = b""
        end = time.time() + timeout
        while time.time() < end:
            _, available, _ = win32pipe.PeekNamedPipe(handle, 0)
            if available:
                _, chunk = win32file.ReadFile(handle, available)
                data += chunk
                if len(data) >= 4 and len(data) >= 4 + struct.unpack(">I", data[:4])[0]:
                    size = struct.unpack(">I", data[:4])[0]
                    return json.loads(data[4:4 + size].decode("utf-8"))
            else:
                time.sleep(0.01)
        raise SdkError("no reply from iCUE")

    # --- equalizer ---
    def eq_device(self):
        """(id, name) of the HS80 equalizer, or None."""
        items = (self.call("com.corsair.icue.eq.devices-list") or {}).get("items", [])
        for item in items:
            if "HS80" in item.get("name", "") and not item.get("noControl"):
                return item["id"], item["name"]
        return (items[0]["id"], items[0]["name"]) if items else None

    def eq_presets(self, device_id: str):
        """[(id, name)] in iCUE's order."""
        items = (self.call("com.corsair.icue.eq.presets-list", {"deviceId": device_id})
                 or {}).get("items", [])
        return [(item["id"], item["name"]) for item in items]

    def activate_eq_preset(self, device_id: str, preset_id: str) -> None:
        # measured: the preset goes in "equalizerId" ("presetId" is refused)
        self.call("com.corsair.icue.eq.activate-preset",
                  {"deviceId": device_id, "equalizerId": preset_id})


def preset_bands() -> dict:
    """Preset id -> list of 10 gains in dB, read from iCUE's preset file ({} if unreadable)."""
    try:
        root = ET.parse(PRESETS_FILE).getroot()
    except (OSError, ET.ParseError):
        return {}
    bands = {}
    for preset in root.iter():
        pid, stages = preset.find("id"), preset.find("stages")
        if pid is not None and stages is not None and pid.text:
            try:
                bands[pid.text] = [round(float(s.text), 1) for s in stages]
            except (TypeError, ValueError):
                continue
    return bands


PROFILES_DIR = Path(os.environ.get("APPDATA", "")) / "Corsair" / "CUE5" / "profiles"
HEADSET_EQ_SELECTOR = "2"  # measured: the HS80's entry in ActiveEqPresetProperty


def saved_active_preset():
    """(preset id, file time) of the active headset EQ preset as iCUE last saved it, or None.
    iCUE writes the profile file roughly 45 seconds after a change, so this lags behind."""
    try:
        files = sorted(PROFILES_DIR.glob("*.cueprofiledata"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return None
    for path in reversed(files):
        try:
            mtime = path.stat().st_mtime
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            continue
        for data in root.iter("data"):
            preset, selector = data.find("activePresetId"), data.find("selector")
            if preset is not None and selector is not None and selector.text == HEADSET_EQ_SELECTOR:
                return preset.text, mtime
    return None
