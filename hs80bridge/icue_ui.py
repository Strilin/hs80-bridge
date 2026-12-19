"""Settings that only iCUE's own window offers, reached through UI Automation.

iCUE's controls carry no names, so they are found by type and order (measured on iCUE 5.54):
the headset's Device Settings page has one slider 0..10 (Mic Boost) and four switches:
Auto-Shutoff, battery gauge in the notification area, Voice Prompts, LED off while the mic is on.
The page is opened with: Home, the first device card (the headset), the gear button of the page.

Qt does not lay out a minimised window, so the window is shown without activation while we work,
and put back as it was afterwards (closed to the tray, minimised or open). The firmware update
button is pressed only by update_firmware(), which the user starts explicitly.
"""

import ctypes
import ctypes.wintypes
import logging
import os
import subprocess
import time
from pathlib import Path

import uiautomation as auto

log = logging.getLogger(__name__)

LAUNCHER = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Corsair" / \
    "Corsair iCUE5 Software" / "iCUE Launcher.exe"
WINDOW_CLASS_PREFIX = "MainWindow_QMLTYPE"
SW_SHOWNOACTIVATE, SW_SHOWMINNOACTIVE = 4, 7
WM_CLOSE = 0x0010
SWITCH_AUTO_SHUTOFF, SWITCH_BATTERY_GAUGE, SWITCH_VOICE_PROMPTS, SWITCH_LED_OFF = range(4)

user32 = ctypes.windll.user32


class UiError(Exception):
    pass


def _icue_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq iCUE.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout
    pids = set()
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1 and parts[0].lower() == "icue.exe":
            pids.add(int(parts[1]))
    return pids


def _find_window():
    pids = _icue_pids()
    for win in auto.GetRootControl().GetChildren():
        if win.ProcessId in pids and (win.ClassName or "").startswith(WINDOW_CLASS_PREFIX):
            return win
    return None


def _walk(win):
    return [c for c, _ in auto.WalkControl(win, maxDepth=60)]


def _visible(ctrl):
    return not ctrl.IsOffscreen


class Session:
    """with Session() as win: ... shows iCUE's window for the work, restores it afterwards."""

    def __init__(self, keep_open=False):
        self.keep_open = keep_open  # leave the window up, e.g. for the firmware update dialog

    def __enter__(self):
        self._init = auto.UIAutomationInitializerInThread()
        win = _find_window()
        self.prior = "open"
        if win is None:
            if not LAUNCHER.exists():
                raise UiError("iCUE is not installed")
            self.prior = "closed"
            subprocess.Popen([str(LAUNCHER)], creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(30):
                time.sleep(0.5)
                win = _find_window()
                if win:
                    break
            if win is None:
                raise UiError("the iCUE window did not appear")
        self.hwnd = win.NativeWindowHandle
        if user32.IsIconic(self.hwnd):
            if self.prior == "open":
                self.prior = "minimized"
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            time.sleep(1.5)
        self.win = win
        return win

    def __exit__(self, *exc):
        try:
            if self.keep_open:
                pass
            elif self.prior == "closed":
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)  # back to the tray
            elif self.prior == "minimized":
                user32.ShowWindow(self.hwnd, SW_SHOWMINNOACTIVE)
        finally:
            del self._init
        return False


def _settings_controls(win):
    controls = [c for c in _walk(win) if _visible(c)]
    switches = [c for c in controls if c.ControlTypeName == "CheckBoxControl"
                and "StyledSwitch" in (c.AutomationId or "")]
    sliders = []
    for c in controls:
        if c.ControlTypeName == "SliderControl":
            try:
                if c.GetRangeValuePattern().Maximum == 10:
                    sliders.append(c)
            except Exception:
                pass
    if len(switches) == 4 and len(sliders) == 1:
        return switches, sliders[0]
    return None


def _invoke(ctrl, wait=2.5):
    ctrl.GetInvokePattern().Invoke()
    time.sleep(wait)


def open_device_settings(win):
    found = _settings_controls(win)
    if found:
        return found
    home = win.ButtonControl(searchDepth=3, Name="Home")
    if not home.Exists(2):
        raise UiError("Home button not found")
    _invoke(home)
    # The headset's card is normally first; right after the receiver restarts (e.g. a mode change)
    # iCUE shows only the receiver's card for a few seconds, so the receiver's page is skipped.
    for attempt in range(8):
        cards = [c for c in _walk(win) if c.ControlTypeName == "ButtonControl"
                 and (c.AutomationId or "").rsplit(".", 1)[-1].startswith("Device_QMLTYPE_")]
        if cards:
            _invoke(cards[0], 4)
            if not _receiver_radios(win):
                break
            _invoke(home, 1.5)
        time.sleep(2)
    else:
        raise UiError("the headset is not in iCUE")
    # the gear: the first small round button below the device list on the device page
    origin = win.GetChildren()[0].BoundingRectangle
    gears = []
    for c in _walk(win):
        r = c.BoundingRectangle
        x, y = r.left - origin.left, r.top - origin.top
        if c.ControlTypeName == "ButtonControl" and r.width() == 24 and r.height() == 24 \
                and 150 < y < 330 and x < 700 and _visible(c):
            gears.append((y, x, c))
    if not gears:
        raise UiError("device settings button not found")
    _invoke(min(gears, key=lambda g: (g[0], g[1]))[2], 3)
    found = _settings_controls(win)
    if not found:
        raise UiError("device settings page not recognised")
    return found


RECEIVER_MODES = ("PlayStation", "Multipoint")  # iCUE's radio buttons on the receiver's page
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x200, 0x201, 0x202, 1


def _click(win, ctrl, wait=2.0):
    """A click posted to iCUE's window: the real mouse, the focus and the screen reader are not
    involved. Needed where iCUE ignores UI Automation (the receiver's mode buttons)."""
    hwnd = win.NativeWindowHandle
    r = ctrl.BoundingRectangle
    point = ctypes.wintypes.POINT((r.left + r.right) // 2, (r.top + r.bottom) // 2)
    user32.ScreenToClient(hwnd, ctypes.byref(point))
    lparam = (point.y << 16) | (point.x & 0xFFFF)
    for message, wparam in ((WM_MOUSEMOVE, 0), (WM_LBUTTONDOWN, MK_LBUTTON), (WM_LBUTTONUP, 0)):
        user32.PostMessageW(hwnd, message, wparam, lparam)
        time.sleep(0.05)
    time.sleep(wait)


def _receiver_radios(win):
    return {c.Name: c for c in _walk(win)
            if c.ControlTypeName == "RadioButtonControl" and c.Name in RECEIVER_MODES and _visible(c)}


def open_receiver_page(win):
    """The receiver's page (mode and pairing). In PlayStation mode iCUE shows two cards
    (headset, receiver), in Multipoint mode only the receiver's; the page is told by its radios."""
    for attempt in range(10):
        radios = _receiver_radios(win)
        if radios:
            return radios
        home = win.ButtonControl(searchDepth=3, Name="Home")
        if home.Exists(1):
            _invoke(home, 1.5)
        cards = [c for c in _walk(win) if c.ControlTypeName == "ButtonControl"
                 and (c.AutomationId or "").rsplit(".", 1)[-1].startswith("Device_QMLTYPE_")]
        for card in reversed(cards):  # the receiver is the last card
            _invoke(card, 2.5)
            radios = _receiver_radios(win)
            if radios:
                return radios
            if home.Exists(1):
                _invoke(home, 1.5)
        time.sleep(2)  # the receiver may be reconnecting
    raise UiError("receiver page not found")


def receiver_mode():
    with Session() as win:
        radios = open_receiver_page(win)
        for name, ctrl in radios.items():
            if ctrl.GetSelectionItemPattern().IsSelected:
                return name
    return None


def set_receiver_mode(mode: str):
    """The receiver restarts after the change (it vanishes from Windows for a second or two)."""
    with Session() as win:
        radios = open_receiver_page(win)
        if not radios[mode].GetSelectionItemPattern().IsSelected:
            log.info("receiver mode -> %s", mode)
            _click(win, radios[mode], 6)
            radios = open_receiver_page(win)
        return next((n for n, c in radios.items() if c.GetSelectionItemPattern().IsSelected), None)


def pair_receiver(report, timeout=300):
    """Measured on iCUE 5.54: "Pair" next to "USB Wireless Receiver Pairing" opens a panel:
    "Connect all the devices you want to pair with a USB cable including the unpaired devices",
    "Connect the SLIPSTREAM WIRELESS USB Receiver.", and "Cancel" / "Start Process"; the latter is
    disabled until a device is connected by cable. report(key_or_text, is_key) speaks; returns
    "started", "timeout" (cancelled) or raises UiError."""
    with Session(keep_open=True) as win:
        open_receiver_page(win)
        label = next((c for c in _walk(win) if c.ControlTypeName == "TextControl"
                      and c.Name == "USB Wireless Receiver Pairing"), None)
        if label is None:
            raise UiError("pairing row not found")
        top = label.BoundingRectangle.top
        buttons = [c for c in _walk(win) if c.ControlTypeName == "ButtonControl" and c.Name == "Pair"
                   and abs(c.BoundingRectangle.top - top) < 20 and _visible(c)]
        if not buttons:
            raise UiError("pair button not found")
        log.warning("receiver pairing started by the user")
        _click(win, buttons[0], 2)
        start = win.ButtonControl(searchDepth=12, Name="Start Process")
        if not start.Exists(5):
            raise UiError("pairing panel did not appear")
        report("pair.instructions", True)
        end = time.time() + timeout
        while time.time() < end:
            if start.Exists(0) and start.IsEnabled:
                break
            time.sleep(1)
        else:
            cancel = win.ButtonControl(searchDepth=12, Name="Cancel")
            if cancel.Exists(1):
                _click(win, cancel, 1)
            return "timeout"
        report("pair.starting", True)
        seen = set(_texts(win))
        _click(win, start, 2)
        end = time.time() + 120
        while time.time() < end:
            for text in _texts(win):
                if text not in seen:
                    seen.add(text)
                    log.info("pairing screen: %s", text)
                    report(text, False)
            time.sleep(1.5)
        return "started"


CONFIG = Path(os.environ.get("APPDATA", "")) / "Corsair" / "CUE5" / "config.cuecfg"


def icue_starts_with_windows():
    """iCUE's "Start on the System Startup" (Settings, General), from its config file; None if unknown.
    (The "iCUE SDK" switch on the SDK page does not matter for us: the automation pipe works with it
    off, measured 2026-12-19.)"""
    try:
        text = CONFIG.read_text(encoding="utf-8")
    except OSError:
        return None
    import re
    found = re.search(r'<value name="StartOnStartup">(true|false)</value>', text)
    return None if not found else found.group(1) == "true"


def set_icue_starts_with_windows(on: bool):
    with Session() as win:
        top = win.BoundingRectangle.top
        gears = [c for c in _walk(win) if c.ControlTypeName == "ButtonControl"
                 and c.BoundingRectangle.width() == 48 and c.BoundingRectangle.top - top < 60]
        if not gears:
            raise UiError("settings button not found")
        _invoke(max(gears, key=lambda c: c.BoundingRectangle.left), 2.5)  # the rightmost: settings
        items = [c for c in _walk(win) if c.ControlTypeName == "ListItemControl"
                 and "PopupMenuDelegate" in (c.AutomationId or "")]
        if items:
            _click(win, items[0], 2)  # General
        switches = [c for c in _walk(win) if c.ControlTypeName == "CheckBoxControl"
                    and "StyledSwitch" in (c.AutomationId or "") and _visible(c)]
        if len(switches) != 1:
            raise UiError("startup switch not found")
        toggle = switches[0].GetTogglePattern()
        if bool(toggle.ToggleState) != on:
            _click(win, switches[0], 2)  # UIA's Toggle only flips the picture in iCUE
        state = bool(switches[0].GetTogglePattern().ToggleState)
        home = win.ButtonControl(searchDepth=3, Name="Home")
        if home.Exists(1):
            _invoke(home, 1)
        return state


BRIGHTNESS_MAX = 182  # iCUE's brightness slider runs 0..182


def _brightness_bar(win):
    for c in _walk(win):
        if c.ControlTypeName == "ProgressBarControl" and _visible(c):
            try:
                if c.GetRangeValuePattern().Maximum == BRIGHTNESS_MAX:
                    return c
            except Exception:
                pass
    raise UiError("brightness slider not found")


def _minutes_field(win):
    for c in _walk(win):
        if c.ControlTypeName == "EditControl" and "TextFieldWithMenu" in (c.AutomationId or "") \
                and _visible(c):
            return c
    raise UiError("auto-off minutes field not found")


def read_settings() -> dict:
    with Session() as win:
        switches, slider = open_device_settings(win)
        try:
            minutes = int(_minutes_field(win).GetValuePattern().Value)
        except (UiError, ValueError):
            minutes = None
        return {"mic_boost": int(round(slider.GetRangeValuePattern().Value)),
                "voice_prompts": switches[SWITCH_VOICE_PROMPTS].GetTogglePattern().ToggleState == 1,
                "brightness": round(_brightness_bar(win).GetRangeValuePattern().Value
                                    * 100 / BRIGHTNESS_MAX),
                "sleep_on": switches[SWITCH_AUTO_SHUTOFF].GetTogglePattern().ToggleState == 1,
                "sleep_minutes": minutes,
                "led_off_mic": switches[SWITCH_LED_OFF].GetTogglePattern().ToggleState == 1,
                "firmware_update": _firmware_offer(win)}


def set_brightness(percent: int) -> int:
    """Percent 0..100; iCUE mixes it into the colours it sends."""
    with Session() as win:
        open_device_settings(win)
        bar = _brightness_bar(win)
        bar.GetRangeValuePattern().SetValue(float(round(max(0, min(100, percent)) * BRIGHTNESS_MAX / 100)))
        time.sleep(1)
        return round(bar.GetRangeValuePattern().Value * 100 / BRIGHTNESS_MAX)


def set_sleep_on(on: bool) -> bool:
    with Session() as win:
        switches, _ = open_device_settings(win)
        switch = switches[SWITCH_AUTO_SHUTOFF]
        if (switch.GetTogglePattern().ToggleState == 1) != on:
            # a posted click: UIA's Toggle sometimes only flips the picture (seen with Voice
            # Prompts and with "Start on the System Startup")
            _click(win, switch, 1.5)
        return switch.GetTogglePattern().ToggleState == 1


def set_sleep_minutes(minutes: int) -> int:
    """Measured: iCUE writes the new time to the headset a few seconds later."""
    with Session() as win:
        open_device_settings(win)
        field = _minutes_field(win)
        field.GetValuePattern().SetValue(str(max(1, min(99, minutes))))
        time.sleep(3)
        return int(field.GetValuePattern().Value)


def set_mic_boost(value: int) -> int:
    with Session() as win:
        _, slider = open_device_settings(win)
        slider.GetRangeValuePattern().SetValue(float(max(0, min(10, value))))
        time.sleep(1)
        return int(round(slider.GetRangeValuePattern().Value))


def set_led_off_mic(on: bool) -> bool:
    """iCUE's "LEDs off while the microphone is on" switch (the 4th on the headset's page)."""
    with Session() as win:
        switches, _ = open_device_settings(win)
        switch = switches[SWITCH_LED_OFF]
        if (switch.GetTogglePattern().ToggleState == 1) != on:
            _click(win, switch, 1.5)
        return switch.GetTogglePattern().ToggleState == 1


def set_voice_prompts(on: bool) -> bool:
    with Session() as win:
        switches, _ = open_device_settings(win)
        switch = switches[SWITCH_VOICE_PROMPTS]
        if (switch.GetTogglePattern().ToggleState == 1) != on:
            # a posted click: UIA's Toggle sometimes only flips the picture (seen with Voice
            # Prompts and with "Start on the System Startup")
            _click(win, switch, 1.5)
        return switch.GetTogglePattern().ToggleState == 1


# --- firmware ---------------------------------------------------------------------------------
def _firmware_offer(win):
    """The text of iCUE's firmware update offer ("v. 5.9.130 is available ..."), or None."""
    for c in _walk(win):
        if c.ControlTypeName == "EditControl" and _visible(c):
            try:
                value = c.GetValuePattern().Value or ""
            except Exception:
                continue
            if "available" in value and "install" in value:
                return value
    return None


def firmware_offer():
    with Session() as win:
        return _firmware_offer(win)


def update_firmware(progress, timeout=600):
    """Measured on iCUE 5.54 (receiver 5.7.115 -> 5.9.130, about 20 seconds):
    "Update Now" -> a panel with three instructions (shown only as pictures of text) and
    "Got It!" / "Cancel" -> "Got It!" -> an "Updating..." button and a progress bar 0..1 ->
    the device disappears for a moment and comes back -> the "Updating..." button is gone.
    progress(percent) is called as the bar moves. Returns True when iCUE no longer shows the
    update running; whether it worked is decided by the caller from the firmware version.
    Only ever called after the user asked for it."""
    with Session(keep_open=True) as win:
        button = win.ButtonControl(searchDepth=12, Name="Update Now")
        if not button.Exists(3):
            raise UiError("no firmware update offered")
        log.warning("firmware update started by the user")
        button.GetInvokePattern().Invoke()
        confirm = win.ButtonControl(searchDepth=12, Name="Got It!")
        if not confirm.Exists(15):
            raise UiError("iCUE's update confirmation did not appear")
        time.sleep(1)
        confirm.GetInvokePattern().Invoke()
        end = time.time() + timeout
        started = gone = 0
        last = -1
        while time.time() < end:
            time.sleep(2)
            updating = win.ButtonControl(searchDepth=12, Name="Updating...").Exists(0)
            if updating:
                started, gone = started + 1, 0
                for c in _walk(win):
                    if c.ControlTypeName == "ProgressBarControl" and _visible(c):
                        try:
                            value = c.GetRangeValuePattern().Value
                        except Exception:
                            continue
                        if value <= 1.0:
                            percent = int(value * 100) // 25 * 25
                            if percent != last:
                                last = percent
                                progress(percent)
                            break
            elif started:
                gone += 1
                if gone >= 3:  # gone for a few seconds: finished
                    return True
        return False


def _texts(win, values_only=False):
    texts = []
    for c in _walk(win):
        if not _visible(c):
            continue
        if c.Name and not (values_only and c.ControlTypeName == "ButtonControl"):
            texts.append(c.Name)
        if c.ControlTypeName in ("EditControl", "TextControl"):
            try:
                value = c.GetValuePattern().Value
            except Exception:
                value = None
            if value:
                texts.append(value)
    return texts
