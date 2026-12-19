"""The headset's Windows audio side (Core Audio), measured on the HS80:

- output endpoint volume = the headphone volume (the volume wheel changes it)
- microphone endpoint volume and mute = iCUE "Mic Vol" and the microphone mute
- sidetone = the mixer path from microphone to headphones in the USB audio function:
  topology node 0x00020008 volume (-42..+4 dB, 2 dB steps), node 0x00020007 mute
The same node ids were found through the receiver and over the USB cable.
All calls must come from one thread with COM initialised (the GUI thread).
"""

import ctypes
import logging
from ctypes import POINTER, byref, c_float, c_int, c_uint, c_void_p
from ctypes.wintypes import BOOL, DWORD, LPWSTR

from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

log = logging.getLogger(__name__)

SIDETONE_VOLUME_ID, SIDETONE_MUTE_ID = 0x00020008, 0x00020007
E_RENDER, E_CAPTURE = 0, 1
DEVICE_STATE_ACTIVE = 1
NAME_MARK = "HS80"


class IPartsList(IUnknown):
    _iid_ = GUID("{6DAA848C-5EB0-45CC-AEA5-998A2CDA1FFB}")


class IPart(IUnknown):
    _iid_ = GUID("{AE2DE0E4-5BCA-4F2D-AA46-5D13F8FDB3A9}")


class IConnector(IUnknown):
    _iid_ = GUID("{9c2c4058-23f5-41de-877a-df3af236a09e}")


class IDeviceTopology(IUnknown):
    _iid_ = GUID("{2A07407E-6497-4A18-9787-32F79BD0D98F}")


class IAudioVolumeLevel(IUnknown):
    _iid_ = GUID("{7FB7B48F-531D-44A2-BCB3-5AD5A134B3DC}")


class IAudioMute(IUnknown):
    _iid_ = GUID("{DF45AEEA-B74A-4B6B-AFAD-2366B6AA012E}")


IPartsList._methods_ = [
    COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_uint))),
    COMMETHOD([], HRESULT, "GetPart", (["in"], c_uint), (["out"], POINTER(POINTER(IPart)))),
]
IPart._methods_ = [
    COMMETHOD([], HRESULT, "GetName", (["out"], POINTER(LPWSTR))),
    COMMETHOD([], HRESULT, "GetLocalId", (["out"], POINTER(c_uint))),
    COMMETHOD([], HRESULT, "GetGlobalId", (["out"], POINTER(LPWSTR))),
    COMMETHOD([], HRESULT, "GetPartType", (["out"], POINTER(c_int))),
    COMMETHOD([], HRESULT, "GetSubType", (["out"], POINTER(GUID))),
    COMMETHOD([], HRESULT, "GetControlInterfaceCount", (["out"], POINTER(c_uint))),
    COMMETHOD([], HRESULT, "GetControlInterface", (["in"], c_uint), (["out"], POINTER(c_void_p))),
    COMMETHOD([], HRESULT, "EnumPartsIncoming", (["out"], POINTER(POINTER(IPartsList)))),
    COMMETHOD([], HRESULT, "EnumPartsOutgoing", (["out"], POINTER(POINTER(IPartsList)))),
    COMMETHOD([], HRESULT, "GetTopologyObject", (["out"], POINTER(POINTER(IDeviceTopology)))),
    COMMETHOD([], HRESULT, "Activate", (["in"], DWORD), (["in"], POINTER(GUID)),
              (["out"], POINTER(POINTER(IUnknown)))),
]
IConnector._methods_ = [
    COMMETHOD([], HRESULT, "GetType", (["out"], POINTER(c_int))),
    COMMETHOD([], HRESULT, "GetDataFlow", (["out"], POINTER(c_int))),
    COMMETHOD([], HRESULT, "ConnectTo", (["in"], c_void_p)),
    COMMETHOD([], HRESULT, "Disconnect"),
    COMMETHOD([], HRESULT, "IsConnected", (["out"], POINTER(BOOL))),
    COMMETHOD([], HRESULT, "GetConnectedTo", (["out"], POINTER(POINTER(IConnector)))),
]
IDeviceTopology._methods_ = [
    COMMETHOD([], HRESULT, "GetConnectorCount", (["out"], POINTER(c_uint))),
    COMMETHOD([], HRESULT, "GetConnector", (["in"], c_uint), (["out"], POINTER(POINTER(IConnector)))),
]
# IPerChannelDbLevel
IAudioVolumeLevel._methods_ = [
    COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint))),
    COMMETHOD([], HRESULT, "GetLevelRange", (["in"], c_uint), (["out"], POINTER(c_float)),
              (["out"], POINTER(c_float)), (["out"], POINTER(c_float))),
    COMMETHOD([], HRESULT, "GetLevel", (["in"], c_uint), (["out"], POINTER(c_float))),
    COMMETHOD([], HRESULT, "SetLevel", (["in"], c_uint), (["in"], c_float), (["in"], c_void_p)),
    COMMETHOD([], HRESULT, "SetLevelUniform", (["in"], c_float), (["in"], c_void_p)),
]
IAudioMute._methods_ = [
    COMMETHOD([], HRESULT, "SetMute", (["in"], BOOL), (["in"], c_void_p)),
    COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(BOOL))),
]


def _endpoints(flow):
    """The active HS80 endpoints of one data flow (IMMDevice list)."""
    enum = AudioUtilities.GetDeviceEnumerator()
    found = []
    collection = enum.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
    for i in range(collection.GetCount()):
        dev = collection.Item(i)
        try:
            name = AudioUtilities.CreateDevice(dev).FriendlyName or ""
        except Exception:
            continue
        if NAME_MARK in name:
            found.append(dev)
    return found


def _endpoint_volume(dev):
    return dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)


class HeadsetAudio:
    """Looked up again with refresh() whenever the headset (re)connects."""

    def __init__(self):
        self.output = None
        self.mic = None
        self.sidetone_volume = None
        self.sidetone_mute = None

    def refresh(self) -> bool:
        self.output = self.mic = self.sidetone_volume = self.sidetone_mute = None
        try:
            render = _endpoints(E_RENDER)
            capture = _endpoints(E_CAPTURE)
            if render:
                self.output = _endpoint_volume(render[0])
                self._find_sidetone(render[0])
            if capture:
                self.mic = _endpoint_volume(capture[0])
        except Exception:
            log.exception("audio lookup failed")
        return self.output is not None

    def _find_sidetone(self, dev):
        topo = dev.Activate(IDeviceTopology._iid_, CLSCTX_ALL, None).QueryInterface(IDeviceTopology)
        start = topo.GetConnector(0).GetConnectedTo().QueryInterface(IPart)
        seen, queue = set(), [start]
        while queue:
            part = queue.pop(0)
            gid = part.GetGlobalId()
            if gid in seen:
                continue
            seen.add(gid)
            local = part.GetLocalId()
            if local == SIDETONE_VOLUME_ID:
                self.sidetone_volume = part.Activate(
                    CLSCTX_ALL, byref(IAudioVolumeLevel._iid_)).QueryInterface(IAudioVolumeLevel)
            elif local == SIDETONE_MUTE_ID:
                self.sidetone_mute = part.Activate(
                    CLSCTX_ALL, byref(IAudioMute._iid_)).QueryInterface(IAudioMute)
            for listing in (part.EnumPartsIncoming, part.EnumPartsOutgoing):
                try:
                    parts = listing()
                    for i in range(parts.GetCount()):
                        queue.append(parts.GetPart(i))
                except Exception:
                    pass

    # --- values (None when the control is missing) -----------------------------------------
    def output_percent(self):
        return round(self.output.GetMasterVolumeLevelScalar() * 100) if self.output else None

    def mic_percent(self):
        return round(self.mic.GetMasterVolumeLevelScalar() * 100) if self.mic else None

    def set_mic_percent(self, value: int) -> None:
        if self.mic:
            self.mic.SetMasterVolumeLevelScalar(max(0, min(100, value)) / 100, None)

    def mic_muted(self):
        return bool(self.mic.GetMute()) if self.mic else None

    def set_mic_muted(self, muted: bool) -> None:
        if self.mic:
            self.mic.SetMute(bool(muted), None)

    def sidetone_on(self):
        return (not self.sidetone_mute.GetMute()) if self.sidetone_mute else None

    def set_sidetone_on(self, on: bool) -> None:
        if self.sidetone_mute:
            self.sidetone_mute.SetMute(not on, None)

    def sidetone_range(self):
        if not self.sidetone_volume:
            return None
        low, high, step = self.sidetone_volume.GetLevelRange(0)
        return low, high, step

    def sidetone_db(self):
        return self.sidetone_volume.GetLevel(0) if self.sidetone_volume else None

    def set_sidetone_db(self, db: float) -> None:
        if self.sidetone_volume:
            self.sidetone_volume.SetLevelUniform(float(db), None)


def set_app_muted(exe_name: str, muted: bool) -> bool:
    """Mute or unmute every audio session of one program in the Windows volume mixer
    (used for iCUE's own sounds). False if the program has no audio session yet."""
    found = False
    for session in AudioUtilities.GetAllSessions():
        if session.Process and session.Process.name().lower() == exe_name.lower():
            found = True
            volume = session.SimpleAudioVolume
            if bool(volume.GetMute()) != muted:
                volume.SetMute(muted, None)
                log.info("%s sounds %s", exe_name, "muted" if muted else "unmuted")
    return found
