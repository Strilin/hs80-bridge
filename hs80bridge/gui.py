"""The window: native controls only, so screen readers need no help with it."""

import logging
import os
import re
import logging.handlers
import sys
import threading
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import wx

from . import __version__, autostart, bragi, i18n, icue, icue_setup, icue_ui, settings, tray
from .audio import HeadsetAudio, set_app_muted
from .i18n import tr
from .presets_dialog import PresetsDialog
from .speech import Speech

log = logging.getLogger(__name__)

POLL_MS = 2000  # looking for the headset and for iCUE
VOLUME_SPEAK_DELAY = 400  # ms after the last wheel step
RETRY_READ_EVERY = 3  # polls between reads while the headset does not answer
SHORT_PRESS = 1.0  # s; longer presses are not EQ changes
EQ_SAVE_DELAY = 90  # s; iCUE saves the active preset about 45 s after a change


class Frame(wx.Frame):
    def __init__(self, config):
        super().__init__(None, title=tr("app_title"), size=(640, 720))
        self.config = config
        self.speech = Speech()
        self.audio = HeadsetAudio()
        self.automation = icue.Automation()
        self.worker = ThreadPoolExecutor(max_workers=1)  # every headset command goes through here
        self.ui_worker = ThreadPoolExecutor(max_workers=1)  # work in iCUE's window
        self.icue_settings = None  # read from iCUE's window: mic_boost, voice_prompts, firmware_update
        self.debounce_timers = {}
        self.icue_restarting = False  # we stop and start iCUE ourselves
        self.firmware_updating = False  # hands off the device meanwhile
        self.rx_switching = False  # the receiver restarts after a mode change
        self.pairing = False
        self.headset = None
        self.connecting = False
        self.link_state = "unknown"  # what we last announced: None / "off" / Link
        self.icue_running = icue.is_running()
        self.info = {}  # battery, charging, mic_up, firmware, brightness, sleep_on, sleep_minutes
        self.eq_device = None
        self.eq_presets = []
        self.eq_bands = {}
        self.eq_active = None  # preset id we believe is active
        self.eq_saved_time = None  # time of iCUE's last saved profile we have seen
        self.last_eq_press = 0.0
        self.button_down_at = None
        self.last_spoken_battery = None
        self.volume_timer = None
        self.poll_count = 0
        self.no_reply_spoken = False
        self.setup_phase = None
        self.setup_started = None

        self.quitting = False
        self._build_menu()
        self._build_controls()
        self.tray = tray.Tray(self)
        self.setup_running = False
        threading.Thread(target=self.check_setup, daemon=True).start()
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self.on_key)
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, lambda e: self.poll(), self.timer)
        self.timer.Start(POLL_MS)
        wx.CallAfter(self.poll)

    # --- building ------------------------------------------------------------------------
    def _build_menu(self):
        bar = wx.MenuBar()
        file_menu = wx.Menu()
        item = file_menu.Append(wx.ID_ANY, tr("menu.speak_status"))
        self.Bind(wx.EVT_MENU, lambda e: self.speak_status(), item)
        file_menu.AppendSeparator()
        item = file_menu.Append(wx.ID_ANY, tr("menu.hide"))
        self.Bind(wx.EVT_MENU, lambda e: self.hide_to_tray(), item)
        item = file_menu.Append(wx.ID_EXIT, tr("menu.exit"))
        self.Bind(wx.EVT_MENU, lambda e: self.quit(), item)
        bar.Append(file_menu, tr("menu.file"))

        lang_menu = wx.Menu()
        choices = [("auto", tr("menu.language_auto"))] + list(i18n.available().items())
        for code, name in choices:
            item = lang_menu.AppendRadioItem(wx.ID_ANY, name)
            item.Check(self.config["language"] == code)
            self.Bind(wx.EVT_MENU, lambda e, c=code: self.set_language(c), item)
        bar.Append(lang_menu, tr("menu.language"))

        help_menu = wx.Menu()
        item = help_menu.Append(wx.ID_HELP, tr("menu.guide"))
        self.Bind(wx.EVT_MENU, lambda e: self.show_help(), item)
        item = help_menu.Append(wx.ID_ABOUT, tr("menu.about"))
        self.Bind(wx.EVT_MENU, lambda e: wx.MessageBox(
            tr("about.text", version=__version__), tr("app_title"), parent=self), item)
        bar.Append(help_menu, tr("menu.help"))
        self.SetMenuBar(bar)

    def _labelled(self, panel, sizer, key, make):
        # The label must be created before its control: screen readers take the static text
        # that precedes a control as its name.
        label = wx.StaticText(panel, label=tr(key))
        widget = make()
        widget.SetName(tr(key))
        sizer.Add(label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer.Add(widget, 0, wx.EXPAND | wx.ALL, 8)
        return widget

    def _page(self, key):
        page = wx.Panel(self.notebook)
        sizer = wx.BoxSizer(wx.VERTICAL)
        page.SetSizer(sizer)
        self.notebook.AddPage(page, tr(key))
        return page, sizer

    def _check(self, page, sizer, key, handler):
        box = wx.CheckBox(page, label=tr(key))
        box.Bind(wx.EVT_CHECKBOX, handler)
        sizer.Add(box, 0, wx.ALL, 8)
        return box

    def _button(self, page, sizer, key, handler):
        button = wx.Button(page, label=tr(key))
        button.Bind(wx.EVT_BUTTON, handler)
        sizer.Add(button, 0, wx.ALL, 8)
        return button

    def _build_controls(self):
        # Ctrl+Tab / Ctrl+Shift+Tab switch between the tabs
        self.notebook = wx.Notebook(self)

        page, sizer = self._page("tab.general")
        self.status = self._labelled(page, sizer, "label.status", lambda: wx.TextCtrl(
            page, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP, size=(-1, 160)))
        self.rx_mode = self._labelled(page, sizer, "label.receiver_mode", lambda: wx.Choice(
            page, choices=[tr("receiver.playstation"), tr("receiver.multipoint")]))
        self.rx_mode.Bind(wx.EVT_CHOICE, self.on_rx_mode)
        self.pair_button = self._button(page, sizer, "label.pair", self.on_pair)
        self.voice_prompts = self._check(page, sizer, "label.voice_prompts", self.on_voice_prompts)
        self.autostart = self._check(page, sizer, "label.autostart", self.on_autostart)
        self.autostart.SetValue(autostart.is_enabled())
        self.icue_autostart = self._check(page, sizer, "label.icue_autostart", self.on_icue_autostart)
        self.firmware_button = self._button(page, sizer, "label.firmware", self.on_firmware)
        self.icue_update_button = self._button(page, sizer, "label.icue_update", self.on_icue_update)
        self.setup_button = self._button(page, sizer, "label.setup", self.on_setup)
        self.setup_button.Hide()
        self.general_sizer = sizer

        page, sizer = self._page("tab.sound")
        self.eq = self._labelled(page, sizer, "label.eq", lambda: wx.Choice(page))
        self.eq.Bind(wx.EVT_CHOICE, self.on_eq)
        self.eq_text = self._labelled(page, sizer, "label.eq_bands", lambda: wx.TextCtrl(
            page, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 160)))
        self.presets_button = self._button(page, sizer, "label.presets", self.on_presets)

        page, sizer = self._page("tab.microphone")
        self.mic_muted = self._check(page, sizer, "label.mic_muted",
                                     lambda e: self.audio.set_mic_muted(self.mic_muted.GetValue()))
        self.mic_level = self._labelled(page, sizer, "label.mic_level",
                                        lambda: wx.Slider(page, minValue=0, maxValue=100))
        self.mic_level.SetPageSize(10)
        self.mic_level.Bind(wx.EVT_SLIDER, lambda e: self.audio.set_mic_percent(self.mic_level.GetValue()))
        self.mic_boost = self._labelled(page, sizer, "label.mic_boost",
                                        lambda: wx.Slider(page, minValue=0, maxValue=10))
        self.mic_boost.SetPageSize(2)
        self.mic_boost.Bind(wx.EVT_SLIDER, self.on_mic_boost)
        self.sidetone_on = self._check(page, sizer, "label.sidetone_on", self.on_sidetone_on)
        self.sidetone_level = self._labelled(page, sizer, "label.sidetone_level",
                                             lambda: wx.Slider(page, minValue=-42, maxValue=4))
        self.sidetone_level.SetLineSize(2)
        self.sidetone_level.SetPageSize(6)
        self.sidetone_level.Bind(wx.EVT_SLIDER, self.on_sidetone_level)

        page, sizer = self._page("tab.headset")
        self.brightness = self._labelled(page, sizer, "label.brightness",
                                         lambda: wx.Slider(page, minValue=0, maxValue=100))
        self.brightness.SetPageSize(10)
        self.brightness.Bind(wx.EVT_SLIDER, self.on_brightness)
        self.light_color = self._labelled(page, sizer, "label.light_color", lambda: wx.Choice(
            page, choices=[tr("color." + name) for name in LIGHT_COLORS]))
        self.light_color.Bind(wx.EVT_CHOICE, self.on_light_color)
        if self.config["light_color"] in LIGHT_COLORS:
            self.light_color.SetSelection(list(LIGHT_COLORS).index(self.config["light_color"]))
        self.led_off_mic = self._check(page, sizer, "label.led_off_mic", self.on_led_off_mic)
        self.sleep_on = self._check(page, sizer, "label.sleep_on", self.on_sleep_on)
        self.sleep_minutes = self._labelled(page, sizer, "label.sleep_minutes",
                                            lambda: wx.SpinCtrl(page, min=1, max=99, initial=10))
        self.sleep_minutes.Bind(wx.EVT_SPINCTRL, self.on_sleep_minutes)
        self.headset_note = wx.StaticText(page, label="")
        sizer.Add(self.headset_note, 0, wx.ALL, 8)

        self.refresh_controls()

    # --- the loop: find the headset, follow iCUE ---------------------------------------------
    def poll(self):
        try:
            self._poll()
        except Exception:
            log.exception("poll")

    def _poll(self):
        self.poll_count += 1
        link = bragi.find_link()
        running = icue.is_running()
        if self.headset and link is not self.headset.link:
            # the receiver restarts after a mode change: that is not a disconnection
            self.disconnect(speak=not self.rx_switching)
        if running != self.icue_running:
            self.icue_running = running
            self.on_icue_changed()
        if self.firmware_updating:
            return
        if isinstance(link, bragi.Link):
            if not self.headset and not self.connecting:
                self.connect(link)
            elif self.headset and self.info.get("battery") is None \
                    and self.poll_count % RETRY_READ_EVERY == 0:
                self.worker.submit(self._read_info, self.headset)
        elif link != self.link_state:
            self.link_state = link
            if not self.rx_switching:
                self.speak(tr("say.switched_off") if link == "off" else tr("say.no_device"))
        if self.icue_running and self.eq_presets:
            self.sync_eq_from_file()
        if self.icue_running:
            # iCUE plays its "mic on / mic off" even with its voice prompts off; the session
            # may be created anew whenever iCUE starts, so this is checked at every poll
            set_app_muted("iCUE.exe", self.config["mute_icue_sounds"])
        if self.headset:
            self.refresh_audio()
        self.refresh_status()

    def connect(self, link):
        self.connecting = True
        headset = bragi.Headset(link, lambda kind, value: wx.CallAfter(self.on_headset_event, kind, value))

        def work():
            ok, info = False, {}
            try:
                ok = headset.open()
                if ok and not icue.is_running():
                    headset.take_software_mode()
                info = self._read_info(headset, deliver=False) if ok else {}
                if ok and link is bragi.RECEIVER:
                    info["rx_mode"] = read_receiver_mode()
            except Exception:  # e.g. the device vanished between finding and opening it
                log.exception("connecting")
                ok = False
            if not ok:
                headset.close()
            wx.CallAfter(self.on_connected, headset if ok else None, info)

        self.worker.submit(work)

    def _read_info(self, headset, deliver=True):
        info = {"battery": self._read_checked(headset, bragi.PROP_BATTERY, 0, 1000)}
        if info["battery"] is not None:
            info.update(
                charging=headset.get(bragi.PROP_BATTERY_STATUS) == bragi.BATTERY_CHARGING,
                mic_up=headset.get(bragi.PROP_MIC_SWITCH) == 1,
                brightness=self._read_checked(headset, bragi.PROP_BRIGHTNESS, 0, 1000),
                sleep_on=headset.get(bragi.PROP_SLEEP_ENABLED),
                sleep_ms=headset.get(bragi.PROP_SLEEP_TIMEOUT, size=4),
                firmware=headset.firmware())
        if deliver:
            wx.CallAfter(self.on_info, headset, info)
        return info

    @staticmethod
    def _read_checked(headset, prop, low, high, tries=4):
        """Replies do not name the property they answer. When iCUE asks something else at the same
        moment (e.g. right after the receiver reconnects) its answer can come back to us: one such
        time the battery read 6940 = 0x1B1C, Corsair's vendor id. So impossible values are read again."""
        for attempt in range(tries):
            value = headset.get(prop)
            if value is None or low <= value <= high:
                return value
            log.warning("property %02X: impossible value %s, reading again", prop, value)
            time.sleep(0.5)
        return None

    def on_connected(self, headset, info):
        self.connecting = False
        if headset is None:
            return
        if self.firmware_updating:  # the update needs the device to itself
            self.worker.submit(headset.close)
            return
        self.headset = headset
        self.link_state = headset.link
        self.audio.refresh()
        # iCUE may have started or stopped while we were connecting
        if headset.software_mode_owned and self.icue_running:
            self.worker.submit(headset.release_software_mode, False)
        elif not headset.software_mode_owned and not self.icue_running:
            self.worker.submit(headset.take_software_mode)
            wx.CallLater(1000, self.apply_lights)
        if self.rx_switching:
            self.rx_switching = False
            mode = info.get("rx_mode")
            self.speak(tr("say.rx_mode_done", mode=self.rx_mode_name(mode)) if mode is not None
                       else tr("say.connected_receiver"), interrupt=True)
            self.info.update({k: v for k, v in info.items() if v is not None})
            if headset.software_mode_owned and info.get("mic_up") is not None:
                self.audio.set_mic_muted(info["mic_up"])
            self.refresh_controls()
            self.apply_lights()
            return
        self.speak(tr("say.connected_receiver" if headset.link is bragi.RECEIVER else "say.connected_cable"))
        self.on_info(headset, info)
        if self.icue_running:
            self.load_eq()
            if self.icue_settings is None:
                self.load_icue_settings()

    def on_info(self, headset, info):
        if headset is not self.headset:
            return
        had_battery = self.info.get("battery") is not None
        self.info.update({k: v for k, v in info.items() if v is not None or k == "battery"})
        if info.get("battery") is None:
            if not had_battery and not self.no_reply_spoken:
                self.no_reply_spoken = True  # said once, not at every retry
                self.speak(tr("say.no_reply"))
        else:
            self.no_reply_spoken = False
            self.last_spoken_battery = self.battery_percent()
            if not had_battery:
                self.speak(tr("say.battery", percent=self.battery_percent()))
            if headset.software_mode_owned and info.get("mic_up") is not None:
                self.audio.set_mic_muted(info["mic_up"])
        self.refresh_controls()
        self.apply_lights()

    def disconnect(self, speak=False):
        headset, self.headset = self.headset, None
        if headset:
            self.worker.submit(headset.close)
        self.info = {}
        self.no_reply_spoken = False
        self.audio = HeadsetAudio()  # the endpoints of the old connection are gone
        if speak:
            self.speak(tr("say.disconnected"))
        self.refresh_controls()

    def on_icue_changed(self):
        if self.icue_restarting:
            return  # a planned restart: no announcements, the headset mode is left to iCUE
        if self.icue_running:
            self.speak(tr("say.icue_started"))
            if self.headset:
                self.worker.submit(self.headset.release_software_mode, False)
            wx.CallLater(4000, self.load_eq)
            wx.CallLater(6000, self.load_icue_settings)
        else:
            self.speak(tr("say.icue_stopped"))
            self.eq_presets, self.eq_device = [], None
            # it may have been uninstalled: then the install button is offered
            wx.CallLater(5000, lambda: threading.Thread(target=self.check_setup, daemon=True).start())
            if self.headset:
                self.worker.submit(self.headset.take_software_mode)
                wx.CallLater(1000, self.apply_lights)
        self.refresh_controls()

    # --- events from the headset ---------------------------------------------------------------
    def on_headset_event(self, kind, value):
        if kind == "lost":
            if self.headset is not None:  # both reader threads report it
                self.disconnect(speak=not self.rx_switching)
        elif kind == "property":
            self.on_property(*value)
        elif kind == "volume":
            if self.config["announce_volume"]:
                if self.volume_timer:
                    self.volume_timer.Stop()
                self.volume_timer = wx.CallLater(VOLUME_SPEAK_DELAY, self.speak_volume)
        elif kind == "button":
            log.info("button %s", "pressed" if value else "released")
            if value:
                self.button_down_at = time.monotonic()
            elif self.button_down_at is not None:
                held = time.monotonic() - self.button_down_at
                self.button_down_at = None
                if held < SHORT_PRESS:
                    self.on_short_press()

    def on_property(self, prop, value):
        if prop == bragi.PROP_MIC_SWITCH:
            up = value == 1
            self.info["mic_up"] = up
            if self.headset and self.headset.software_mode_owned:
                self.audio.set_mic_muted(up)  # iCUE does this itself when it runs
            # iCUE mutes about half a second after the boom moves; show it then
            wx.CallLater(1500, self.refresh_audio)
            log.info("microphone %s", "raised" if up else "lowered")
            self.apply_lights()
            if self.config["announce_mic"] and (not self.icue_running
                                                or self.config["announce_mic_with_icue"]):
                self.speak(tr("say.mic_off" if up else "say.mic_on"), interrupt=True)
        elif prop == bragi.PROP_BATTERY:
            self.info["battery"] = value
            self.apply_lights()
            percent = self.battery_percent()
            step = self.config["announce_battery_step"]
            if self.last_spoken_battery is None or (step and abs(percent - self.last_spoken_battery) >= step):
                self.last_spoken_battery = percent
                self.speak(tr("say.battery", percent=percent))
        elif prop == bragi.PROP_BATTERY_STATUS:
            charging = value == bragi.BATTERY_CHARGING
            if charging != self.info.get("charging"):
                self.speak(tr("say.charging" if charging else "say.not_charging"))
            self.info["charging"] = charging
        else:
            log.info("property %02x = %s", prop, value)
        self.refresh_status()

    def speak_volume(self):
        self.volume_timer = None
        percent = self.audio.output_percent()
        if percent is not None:
            self.speak(tr("say.volume", percent=percent), interrupt=True)

    # --- equalizer through iCUE --------------------------------------------------------------
    def on_short_press(self):
        """iCUE moves to the next EQ preset on a short press of the dial; it says nothing,
        and saves the change only much later, so we follow its order ourselves.
        Without iCUE the press speaks a short status instead (chosen in testing)."""
        if not self.icue_running:
            self.speak_short_status()
            return
        if not self.eq_presets or self.eq_active is None:
            log.info("dial press, but the EQ list is not loaded yet")
            self.load_eq()
            return
        ids = [pid for pid, _ in self.eq_presets]
        if self.eq_active not in ids:
            return
        index = (ids.index(self.eq_active) + 1) % len(ids)
        self.eq_active = ids[index]
        self.last_eq_press = time.monotonic()
        name = self.eq_presets[index][1]
        log.info("dial press, EQ now %s", name)
        self.eq.SetSelection(index)
        self.show_bands(self.eq_active)
        self.speak(tr("say.eq", name=name), interrupt=True)

    def sync_eq_from_file(self):
        """Take over what iCUE saved, unless the user pressed the dial since it was written."""
        saved = icue.saved_active_preset()
        if not saved or saved[1] == self.eq_saved_time:
            return
        self.eq_saved_time = saved[1]
        if time.monotonic() - self.last_eq_press < EQ_SAVE_DELAY:
            return
        if saved[0] != self.eq_active:
            log.info("EQ from iCUE profile: %s", saved[0])
            self.eq_active = saved[0]
            ids = [pid for pid, _ in self.eq_presets]
            if saved[0] in ids and wx.Window.FindFocus() is not self.eq:
                self.eq.SetSelection(ids.index(saved[0]))
                self.show_bands(saved[0])

    def on_presets(self, _event):
        try:
            presets, _ = icue.load_library()
        except Exception:
            log.exception("preset library")
            wx.MessageBox(tr("presets.unreadable"), tr("app_title"), wx.ICON_ERROR, self)
            return
        with PresetsDialog(self, presets, self.eq_active) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            new_presets, active = dlg.result()
            changed = dlg.changed
        if changed:
            self.save_presets(new_presets, active)
            return
        # nothing to save: no need to restart iCUE, only switch the preset if another was chosen
        ids = [preset_id for preset_id, _ in self.eq_presets]
        if active in ids and active != self.eq_active:
            self.eq.SetSelection(ids.index(active))
            self.on_eq(None)

    def save_presets(self, presets, active):
        self.icue_restarting = True
        self.refresh_controls()
        self.speak(tr("say.presets_saving"), interrupt=True)
        name = next((p["name"] for p in presets if p["id"] == active), None)

        def work():
            try:
                automation = icue.restart_with(lambda: icue.save_library(presets))
                device = automation.eq_device()
                if active and device:
                    time.sleep(2)
                    automation.activate_eq_preset(device[0], active)
                ok = True
            except Exception:
                log.exception("saving presets")
                ok = False
            wx.CallAfter(self.presets_saved, ok, active, name)

        self.ui_worker.submit(work)

    def presets_saved(self, ok, active, name):
        self.icue_restarting = False
        self.icue_running = icue.is_running()
        if ok and active:
            self.eq_active = active
            self.last_eq_press = time.monotonic()
        self.speak(tr("say.presets_saved", name=name) if ok and name else
                   tr("say.presets_saved_plain") if ok else tr("say.presets_failed"), interrupt=True)
        self.load_eq()
        self.refresh_controls()

    def load_eq(self, attempt=0):
        if not self.icue_running:
            return

        def work():
            try:
                device = self.automation.eq_device()
                presets = self.automation.eq_presets(device[0]) if device else []
            except icue.SdkError as e:
                log.warning("EQ list (attempt %d): %s", attempt + 1, e)
                device, presets = None, []
            if not presets and attempt < 8:
                # iCUE may still be starting: right after a start it answers, but has not found
                # the headset yet and gives an empty list (seen 2026-12-19)
                if device is not None or attempt:
                    log.info("EQ list (attempt %d): empty, asking again", attempt + 1)
                wx.CallAfter(wx.CallLater, 5000, self.load_eq, attempt + 1)
                return
            wx.CallAfter(self.on_eq_loaded, device, presets, icue.preset_bands())

        threading.Thread(target=work, daemon=True).start()

    def on_eq_loaded(self, device, presets, bands):
        self.eq_device, self.eq_presets, self.eq_bands = device, presets, bands
        self.eq_saved_time = None
        self.refresh_controls()
        self.sync_eq_from_file()

    def on_eq(self, _event):
        index = self.eq.GetSelection()
        if not self.eq_device or not 0 <= index < len(self.eq_presets):
            return
        preset_id, name = self.eq_presets[index]
        self.show_bands(preset_id)
        self.eq_active = preset_id
        self.last_eq_press = time.monotonic()

        def work():
            # The screen reader already reads the list item, so success is silent.
            try:
                self.automation.activate_eq_preset(self.eq_device[0], preset_id)
                log.info("EQ preset %s", name)
                return
            except icue.SdkError:
                log.exception("EQ activate, asking iCUE for the device again")
            try:  # the headset may have reconnected (e.g. after sleeping)
                device = self.automation.eq_device()
                if device:
                    self.automation.activate_eq_preset(device[0], preset_id)
                    self.eq_device = device
                    log.info("EQ preset %s (second try)", name)
                    return
            except icue.SdkError:
                log.exception("EQ activate, second try")
            wx.CallAfter(self.speak, tr("say.eq_failed"), True)

        threading.Thread(target=work, daemon=True).start()

    def show_bands(self, preset_id):
        gains = self.eq_bands.get(preset_id)
        if not gains:
            self.eq_text.SetValue(tr("eq.bands_unknown"))
            return
        self.eq_text.SetValue("\n".join(tr("eq.band", band=b, gain=f"{g:+g}")
                                        for b, g in zip(icue.BANDS, gains)))

    # --- user changes ---------------------------------------------------------------------
    def on_sidetone_on(self, _event):
        self.audio.set_sidetone_on(self.sidetone_on.GetValue())
        self.sidetone_level.Enable(self.sidetone_on.GetValue())

    def on_sidetone_level(self, _event):
        value = self.sidetone_level.GetValue()
        value -= value % 2  # the hardware has 2 dB steps
        self.audio.set_sidetone_db(value)

    def on_brightness(self, _event):
        if self.icue_running:
            self.debounce("brightness", icue_ui.set_brightness, self.brightness.GetValue())
        elif self.headset:
            value = self.brightness.GetValue() * 10
            self.worker.submit(self.headset.set, bragi.PROP_BRIGHTNESS, value)
            self.info["brightness"] = value
            self.apply_lights()

    def on_sleep_on(self, _event):
        on = self.sleep_on.GetValue()
        self.sleep_minutes.Enable(on)
        if self.icue_running:
            self.run_icue_change("sleep_on", icue_ui.set_sleep_on, on)
        elif self.headset:
            self.worker.submit(self.headset.set, bragi.PROP_SLEEP_ENABLED, int(on))
            self.info["sleep_on"] = int(on)

    def on_light_color(self, _event):
        self.config["light_color"] = list(LIGHT_COLORS)[self.light_color.GetSelection()]
        settings.save(self.config)
        if self.icue_running:
            self.speak(tr("say.light_color_later"))
        self.apply_lights()

    def on_led_off_mic(self, _event):
        on = self.led_off_mic.GetValue()
        if self.icue_running:
            self.run_icue_change("led_off_mic", icue_ui.set_led_off_mic, on)
        else:
            self.config["led_off_mic"] = on
            settings.save(self.config)
            self.apply_lights()

    def apply_lights(self):
        """Without iCUE we own software mode, and then the headset is dark unless we send colours:
        the logo in the chosen colour (scaled by the brightness), the mic LED red while muted, the
        status LED red when the battery is low. Not checked by a sighted person."""
        headset = self.headset
        if headset is None or self.icue_running:
            return
        brightness = self.info.get("brightness")
        scale = 1.0 if brightness is None else max(0, min(1000, brightness)) / 1000
        mic_on = self.info.get("mic_up") is False
        dark = self.config["led_off_mic"] and mic_on
        logo = (0, 0, 0) if dark else tuple(round(c * scale) for c in LIGHT_COLORS.get(
            self.config["light_color"], (255, 255, 255)))
        mic = (0, 0, 0) if dark or mic_on else (round(255 * max(scale, 0.3)), 0, 0)
        percent = self.battery_percent()
        status = (round(255 * max(scale, 0.3)), 0, 0) if percent is not None and percent <= 15 \
            and not dark else (0, 0, 0)
        self.worker.submit(headset.set_lights, logo, status, mic)

    def on_sleep_minutes(self, _event):
        if self.icue_running:
            self.debounce("sleep_minutes", icue_ui.set_sleep_minutes, self.sleep_minutes.GetValue())
        elif self.headset:
            ms = self.sleep_minutes.GetValue() * 60000
            self.worker.submit(self.headset.set, bragi.PROP_SLEEP_TIMEOUT, ms, 4)
            self.info["sleep_ms"] = ms

    def debounce(self, key, func, value, delay=700):
        """Sliders and spin boxes send many steps; only the last one goes to iCUE."""
        timer = self.debounce_timers.get(key)
        if timer:
            timer.Stop()
        self.debounce_timers[key] = wx.CallLater(delay, self.run_icue_change, key, func, value)

    def run_icue_change(self, key, func, value):
        def work():
            try:
                done = func(value)
            except Exception:
                log.exception("iCUE %s", key)
                done = None
            wx.CallAfter(self.after_icue_change, key, done, value)

        self.ui_worker.submit(work)

    # --- showing state ----------------------------------------------------------------------
    def battery_percent(self):
        battery = self.info.get("battery")
        return None if battery is None else round(battery / 10)

    def status_lines(self):
        lines = []
        if self.setup_phase:
            minutes = int((time.time() - self.setup_started) // 60)
            lines.append(tr("status.setup", phase=tr(self.setup_phase), minutes=minutes))
        if not self.headset:
            return lines + [tr("status.off") if self.link_state == "off" else tr("status.none")]
        lines += [tr("status.receiver" if self.headset.link is bragi.RECEIVER else "status.cable")]
        if self.info.get("battery") is None:
            lines.append(tr("status.no_reply"))
        else:
            lines.append(tr("status.battery", percent=self.battery_percent()))
            lines.append(tr("status.charging" if self.info.get("charging") else "status.not_charging"))
            lines.append(tr("status.mic_up" if self.info.get("mic_up") else "status.mic_down"))
            if self.info.get("firmware"):
                lines.append(tr("status.firmware", version=self.info["firmware"]))
        lines.append(tr("status.icue_on" if self.icue_running else "status.icue_off"))
        if self.icue_running and self.icue_settings and self.icue_settings.get("firmware_update"):
            lines.append(tr("status.firmware_offer", text=self.icue_settings["firmware_update"]))
        return lines

    def refresh_status(self):
        text = "\n".join(self.status_lines())
        if self.status.GetValue() != text:
            self.status.SetValue(text)

    # --- the receiver ---------------------------------------------------------------------------
    @staticmethod
    def rx_mode_name(mode):
        return tr("receiver.playstation" if mode == bragi.RECEIVER_PLAYSTATION else "receiver.multipoint")

    def on_rx_mode(self, _event):
        mode = bragi.RECEIVER_PLAYSTATION if self.rx_mode.GetSelection() == 0 else bragi.RECEIVER_MULTIPOINT
        if mode == self.info.get("rx_mode") or self.rx_switching:
            return
        self.rx_switching = True
        self.speak(tr("say.rx_switching"), interrupt=True)

        def work():
            ok = set_receiver_mode(mode)
            wx.CallAfter(self.after_rx_mode, ok)

        self.worker.submit(work)

    def after_rx_mode(self, ok):
        if not ok:
            self.rx_switching = False
            self.speak(tr("say.rx_mode_failed"), interrupt=True)
            self.refresh_controls()
            return

        def give_up():  # the receiver did not come back in time
            if self.rx_switching:
                self.rx_switching = False
                self.refresh_controls()

        wx.CallLater(20000, give_up)

    def on_pair(self, _event):
        if self.pairing or not self.icue_running:
            return
        if wx.MessageBox(tr("pair.ask"), tr("app_title"), wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
                         self) != wx.YES:
            return
        self.pairing = True
        self.refresh_controls()
        self.speak(tr("say.pair_started"), interrupt=True)

        def work():
            try:
                result = icue_ui.pair_receiver(
                    lambda text, is_key: wx.CallAfter(self.speak, tr(text) if is_key else text, True))
            except Exception:
                log.exception("pairing")
                result = False
            wx.CallAfter(self.after_pair, result)

        self.ui_worker.submit(work)

    def after_pair(self, result):
        self.pairing = False
        key = {"started": "say.pair_ended", "timeout": "say.pair_timeout"}.get(result, "say.pair_failed")
        self.speak(tr(key), interrupt=True)
        self.refresh_controls()

    def show_help(self):
        with HelpDialog(self) as dialog:
            dialog.ShowModal()

    def speak_short_status(self):
        if self.info.get("battery") is None:
            return
        parts = [tr("say.battery", percent=self.battery_percent())]
        if self.info.get("charging"):
            parts.append(tr("say.charging"))
        parts.append(tr("say.mic_off" if self.info.get("mic_up") else "say.mic_on"))
        self.speak(" ".join(parts), interrupt=True)

    # --- installing iCUE ---------------------------------------------------------------------
    def check_setup(self):
        try:
            missing = not icue_setup.installed() or icue_setup.hs80_package_installed() is False
        except Exception:
            log.exception("setup check")
            missing = False
        wx.CallAfter(self.on_setup_checked, missing)

    def on_setup_checked(self, missing):
        self.setup_button.Show(missing)
        self.general_sizer.Layout()
        if missing:
            key = "say.setup_needed" if icue_setup.installed() else "say.icue_missing"
            self.speak(tr(key))

    def on_setup(self, _event):
        if self.setup_running:
            return
        if wx.MessageBox(tr("setup.ask"), tr("app_title"), wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        self.setup_running = True
        self.setup_button.Disable()
        self.setup_started = time.time()
        say = lambda key: wx.CallAfter(self.on_setup_phase, key)

        def work():
            try:
                result = icue_setup.setup(say)
            except Exception:
                log.exception("setup")
                result = "failed"
            wx.CallAfter(self.setup_done, result)

        threading.Thread(target=work, daemon=True).start()

    def on_icue_update(self, _event):
        if self.setup_running:
            return
        self.setup_running = True
        self.icue_update_button.Disable()
        self.speak(tr("say.update_checking"), interrupt=True)

        def work():
            try:
                versions = icue_setup.update_available()
            except Exception:
                log.exception("iCUE update check")
                versions = None
            wx.CallAfter(self.ask_icue_update, versions)

        threading.Thread(target=work, daemon=True).start()

    def ask_icue_update(self, versions):
        self.setup_running = False
        self.icue_update_button.Enable()
        if versions is None or versions[0] is None:
            self.speak(tr("say.update_check_failed"), interrupt=True)
            return
        installed, available = versions
        if not available:
            self.speak(tr("say.update_none", version=installed), interrupt=True)
            return
        if wx.MessageBox(tr("update.ask", installed=installed, available=available), tr("app_title"),
                         wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
            return
        self.setup_running = True
        self.icue_update_button.Disable()
        self.icue_restarting = True  # the installer stops and starts iCUE: no announcements meanwhile
        say = lambda key: wx.CallAfter(self.speak, tr(key), True)

        def work():
            ok = icue_setup.upgrade_icue(say)
            wx.CallAfter(self.icue_update_done, ok)

        threading.Thread(target=work, daemon=True).start()

    def icue_update_done(self, ok):
        self.setup_running = False
        self.icue_restarting = False
        self.icue_update_button.Enable()
        self.speak(tr("say.update_done" if ok else "say.update_failed"), interrupt=True)
        wx.CallLater(5000, self.load_eq)
        wx.CallLater(8000, self.load_icue_settings)

    def on_setup_phase(self, key):
        self.setup_phase = key
        self.speak(tr(key), interrupt=True)
        self.refresh_status()

    def setup_done(self, result):
        self.setup_running = False
        self.setup_phase = None
        self.setup_button.Enable()
        log.info("setup result: %s", result)
        if result == "failed":
            return
        self.setup_button.Hide()
        self.general_sizer.Layout()
        if result == "restart":
            self.speak(tr("say.setup_restart"), interrupt=True)
            wx.MessageBox(tr("setup.restart"), tr("app_title"), wx.ICON_INFORMATION, self)
        else:
            self.speak(tr("say.setup_done"), interrupt=True)

    def speak_status(self):
        self.speak(" ".join(self.status_lines()), interrupt=True)

    def refresh_audio(self):
        """Follow changes made elsewhere (iCUE, Windows), but not under the user's hands."""
        focus = wx.Window.FindFocus()
        # Check boxes always follow (the user cannot be in the middle of changing one);
        # sliders only when they do not have the focus.
        if self.audio.sidetone_on() is not None:
            self.sidetone_on.SetValue(self.audio.sidetone_on())
        db = self.audio.sidetone_db()
        if self.sidetone_level is not focus and db is not None:
            self.sidetone_level.SetValue(int(round(db)))
        mic = self.audio.mic_percent()
        if self.mic_level is not focus and mic is not None:
            self.mic_level.SetValue(mic)
        muted = self.audio.mic_muted()
        if muted is not None:
            self.mic_muted.SetValue(muted)

    def refresh_controls(self):
        connected = self.headset is not None and self.info.get("battery") is not None
        has_audio = self.audio.output is not None and self.headset is not None
        self.sidetone_on.Enable(has_audio and self.audio.sidetone_mute is not None)
        self.sidetone_level.Enable(has_audio and bool(self.audio.sidetone_on()))
        self.mic_level.Enable(has_audio and self.audio.mic is not None)
        self.mic_muted.Enable(has_audio and self.audio.mic is not None)
        if has_audio:
            self.refresh_audio()

        # with iCUE running these go through iCUE's window, otherwise straight to the headset
        via_icue = self.icue_running and self.icue_settings is not None
        usable = via_icue or (connected and not self.icue_running)
        focus = wx.Window.FindFocus()
        if via_icue:
            values = (self.icue_settings.get("brightness"), self.icue_settings.get("sleep_on"),
                      self.icue_settings.get("sleep_minutes"))
        else:
            ms = self.info.get("sleep_ms")
            values = (None if self.info.get("brightness") is None else round(self.info["brightness"] / 10),
                      None if self.info.get("sleep_on") is None else bool(self.info["sleep_on"]),
                      max(1, round(ms / 60000)) if ms else None)
        self.brightness.Enable(usable)
        self.sleep_on.Enable(usable)
        if values[0] is not None and focus is not self.brightness:
            self.brightness.SetValue(values[0])
        if values[1] is not None:
            self.sleep_on.SetValue(values[1])
        if values[2] is not None and focus is not self.sleep_minutes:
            self.sleep_minutes.SetValue(values[2])
        self.sleep_minutes.Enable(usable and self.sleep_on.GetValue())
        # not disabled under iCUE: a disabled control is skipped by Tab, the user would not find it
        self.light_color.Enable(connected)
        self.led_off_mic.Enable(via_icue or (connected and not self.icue_running))
        if via_icue and self.icue_settings.get("led_off_mic") is not None:
            self.led_off_mic.SetValue(self.icue_settings["led_off_mic"])
        elif not self.icue_running:
            self.led_off_mic.SetValue(self.config["led_off_mic"])
        note = "" if usable else tr("control.not_connected")
        if usable and self.icue_running:
            note = tr("control.lights_by_icue")
        if self.headset_note.GetLabel() != note:
            self.headset_note.SetLabel(note)

        names = [name for _, name in self.eq_presets] if self.icue_running else []
        if self.eq.GetItems() != names:
            selected = self.eq.GetStringSelection()
            self.eq.Set(names)
            if selected in names:
                self.eq.SetStringSelection(selected)
        self.eq.Enable(bool(names) and self.icue_running)
        if not names:
            self.eq_text.SetValue(tr("eq.no_icue") if not self.icue_running else "")
        on_receiver = self.headset is not None and self.headset.link is bragi.RECEIVER
        self.rx_mode.Enable(on_receiver and not self.rx_switching)
        mode = self.info.get("rx_mode")
        if mode in (bragi.RECEIVER_PLAYSTATION, bragi.RECEIVER_MULTIPOINT) \
                and wx.Window.FindFocus() is not self.rx_mode:
            self.rx_mode.SetSelection(0 if mode == bragi.RECEIVER_PLAYSTATION else 1)
        self.pair_button.Enable(self.icue_running and not self.pairing)
        from_icue = self.icue_running and self.icue_settings is not None
        self.mic_boost.Enable(from_icue)
        self.voice_prompts.Enable(from_icue)
        self.firmware_button.Enable(self.icue_running)
        if self.icue_update_button.IsShown() != icue_setup.installed():
            self.icue_update_button.Show(icue_setup.installed())
            self.general_sizer.Layout()
        starts = icue_ui.icue_starts_with_windows()
        self.icue_autostart.Enable(self.icue_running and starts is not None)
        if starts is not None:
            self.icue_autostart.SetValue(starts)
        self.presets_button.Enable(self.icue_running and not self.icue_restarting)
        if from_icue:
            if wx.Window.FindFocus() is not self.mic_boost:
                self.mic_boost.SetValue(self.icue_settings["mic_boost"])
            self.voice_prompts.SetValue(self.icue_settings["voice_prompts"]
                                        and not self.config["mute_icue_sounds"])
        self.refresh_status()

    def speak(self, text, interrupt=False):
        self.speech.speak(text, interrupt)

    def set_language(self, code):
        self.config["language"] = code
        settings.save(self.config)
        wx.MessageBox(tr("language.restart"), tr("app_title"), parent=self)

    # --- settings in iCUE's window ----------------------------------------------------------
    def load_icue_settings(self, attempt=0):
        if not self.icue_running:
            return

        def work():
            try:
                result = icue_ui.read_settings()
            except Exception:
                log.exception("reading iCUE settings")
                result = None
                if attempt < 3:  # iCUE may still be starting
                    wx.CallAfter(wx.CallLater, 8000, self.load_icue_settings, attempt + 1)
                    return
            wx.CallAfter(self.on_icue_settings, result)

        self.ui_worker.submit(work)

    def on_icue_settings(self, result):
        if result is not None:
            log.info("iCUE settings: %s", result)
            self.icue_settings = result
        self.refresh_controls()

    def on_mic_boost(self, _event):
        self.debounce("mic_boost", icue_ui.set_mic_boost, self.mic_boost.GetValue())

    def on_voice_prompts(self, _event):
        value = self.voice_prompts.GetValue()
        self.config["mute_icue_sounds"] = not value
        self.config["announce_mic_with_icue"] = not value
        settings.save(self.config)
        set_app_muted("iCUE.exe", not value)
        self.run_icue_change("voice_prompts", icue_ui.set_voice_prompts, value)

    def after_icue_change(self, key, done, wanted):
        close_enough = key == "brightness" and done is not None and abs(done - wanted) <= 1
        if done is None or (done != wanted and not close_enough):
            self.speak(tr("say.icue_change_failed"), interrupt=True)
            self.load_icue_settings()
            return
        log.info("iCUE %s = %s", key, done)
        if self.icue_settings is not None:
            self.icue_settings[key] = done

    def on_firmware(self, _event):
        self.firmware_button.Disable()

        def work():
            try:
                offer = icue_ui.firmware_offer()
            except Exception:
                log.exception("firmware offer")
                offer = False
            wx.CallAfter(self.ask_firmware, offer)

        self.ui_worker.submit(work)

    def ask_firmware(self, offer):
        self.firmware_button.Enable(self.icue_running)
        if offer is False:
            wx.MessageBox(tr("firmware.error"), tr("app_title"), wx.ICON_ERROR, self)
            return
        if not offer:
            wx.MessageBox(tr("firmware.none"), tr("app_title"), wx.ICON_INFORMATION, self)
            return
        answer = wx.MessageBox(tr("firmware.ask", text=offer), tr("app_title"),
                               wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self)
        if answer != wx.YES:
            return
        self.firmware_button.Disable()
        self.speak(tr("say.firmware_started"), interrupt=True)
        # iCUE asks to quit other programs that talk to the hardware: that includes us
        self.firmware_updating = True
        self.disconnect()
        wanted = re.search(r"\d+(?:\.\d+)+", offer)
        wanted = wanted.group(0) if wanted else None

        def work():
            try:
                finished = icue_ui.update_firmware(
                    lambda percent: wx.CallAfter(self.speak, tr("say.firmware_progress", percent=percent)))
            except Exception:
                log.exception("firmware update")
                finished = False
            time.sleep(5)  # the device comes back after the update
            versions = firmware_versions()
            log.info("firmware after update: %s (wanted %s)", versions, wanted)
            wx.CallAfter(self.firmware_done, finished, wanted, versions)

        self.ui_worker.submit(work)

    def firmware_done(self, finished, wanted, versions):
        self.firmware_updating = False
        if wanted and wanted in versions.values():
            self.speak(tr("say.firmware_done", version=wanted), interrupt=True)
        elif finished:
            self.speak(tr("say.firmware_unknown"), interrupt=True)
        else:
            self.speak(tr("say.firmware_failed"), interrupt=True)
        self.firmware_button.Enable(self.icue_running)
        self.load_icue_settings()

    # --- tray -------------------------------------------------------------------------------
    def hide_to_tray(self, speak=True):
        self.Hide()
        if speak:
            self.speak(tr("say.in_tray"), interrupt=True)

    def show_window(self):
        if self.IsIconized():
            self.Iconize(False)
        self.Show()
        self.Raise()
        self.SetFocus()
        self.notebook.SetFocus()

    def on_icue_autostart(self, _event):
        wanted = self.icue_autostart.GetValue()

        def work():
            try:
                done = icue_ui.set_icue_starts_with_windows(wanted)
            except Exception:
                log.exception("iCUE startup")
                done = None
            wx.CallAfter(self.after_icue_autostart, wanted, done)

        self.ui_worker.submit(work)

    def after_icue_autostart(self, wanted, done):
        if done != wanted:
            self.speak(tr("say.icue_change_failed"), interrupt=True)
        elif not done:
            self.speak(tr("say.icue_autostart_off"), interrupt=True)
        self.refresh_controls()

    def on_autostart(self, _event):
        try:
            autostart.set_enabled(self.autostart.GetValue())
        except OSError:
            log.exception("autostart")
            self.autostart.SetValue(autostart.is_enabled())

    def on_key(self, event):
        if event.GetKeyCode() == wx.WXK_ESCAPE and not event.HasAnyModifiers():
            self.hide_to_tray()
        else:
            event.Skip()

    def quit(self):
        self.quitting = True
        self.Close()

    def on_close(self, event):
        if not self.quitting and event.CanVeto():
            event.Veto()
            self.hide_to_tray()
            return
        if self.tray:
            self.tray.RemoveIcon()
            self.tray.Destroy()
        self.timer.Stop()
        headset, self.headset = self.headset, None
        if headset:
            # restore the hardware mode before the process ends
            try:
                self.worker.submit(headset.close).result(timeout=5)
            except Exception:  # the worker is busy: exit anyway
                log.warning("could not restore the headset mode in time")
        self.worker.shutdown(wait=False)
        self.ui_worker.shutdown(wait=False, cancel_futures=True)
        event.Skip()


HELP_DIR = Path(__file__).resolve().parent / "help"
LIGHT_COLORS = {"white": (255, 255, 255), "red": (255, 0, 0), "green": (0, 255, 0),
                "blue": (0, 0, 255), "yellow": (255, 200, 0), "orange": (255, 80, 0),
                "purple": (160, 0, 255), "cyan": (0, 220, 255), "off": (0, 0, 0)}


class HelpDialog(wx.Dialog):
    """The guide in a read-only text field: read it line by line with the arrow keys."""

    def __init__(self, parent):
        super().__init__(parent, title=tr("help.title"), size=(760, 560),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        path = HELP_DIR / f"{i18n.current()}.txt"
        if not path.exists():
            path = HELP_DIR / "en.txt"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = tr("help.missing")
        sizer = wx.BoxSizer(wx.VERTICAL)
        label = wx.StaticText(self, label=tr("help.title"))
        field = wx.TextCtrl(self, value=text, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
        field.SetName(tr("help.title"))
        close = wx.Button(self, wx.ID_CANCEL, tr("help.close"))
        sizer.Add(label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        sizer.Add(field, 1, wx.EXPAND | wx.ALL, 8)
        sizer.Add(close, 0, wx.ALIGN_RIGHT | wx.ALL, 8)
        self.SetSizer(sizer)
        field.SetInsertionPoint(0)
        field.SetFocus()


def read_receiver_mode():
    device = bragi.Headset(bragi.RECEIVER_UNIT, lambda kind, value: None)
    try:
        return device.get(bragi.PROP_RECEIVER_MODE) if device.open() else None
    except Exception:
        log.exception("receiver mode")
        return None
    finally:
        device.close()


def set_receiver_mode(mode) -> bool:
    device = bragi.Headset(bragi.RECEIVER_UNIT, lambda kind, value: None)
    try:
        if not device.open():
            return False
        # The receiver refuses the change (status 03) in hardware mode, which it is in without
        # iCUE; in software mode it takes it (measured 2026-12-19). It restarts right after.
        own = device.get(bragi.PROP_MODE) != bragi.MODE_SOFTWARE
        if own:
            device.set(bragi.PROP_MODE, bragi.MODE_SOFTWARE)
        ok = device.set(bragi.PROP_RECEIVER_MODE, mode)
        log.info("receiver mode -> %s: %s", mode, ok)
        if own and not ok:
            device.set(bragi.PROP_MODE, bragi.MODE_HARDWARE)
        return bool(ok)
    except Exception:
        log.exception("receiver mode")
        return False
    finally:
        device.close()


def firmware_versions():
    """Firmware of the receiver and of the headset, as far as they answer: {"receiver": .., "headset": ..}."""
    versions = {}
    link = bragi.find_link()
    if not isinstance(link, bragi.Link):
        return versions
    targets = [("headset", link)]
    if link is bragi.RECEIVER:
        targets.append(("receiver", bragi.RECEIVER_UNIT))
    for name, target in targets:
        device = bragi.Headset(target, lambda kind, value: None)
        try:
            if device.open():
                version = device.firmware()
                if version:
                    versions[name] = version
        except Exception:
            log.exception("firmware version of %s", name)
        finally:
            device.close()
    return versions


def setup_logging():
    path = settings.log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def main():
    setup_logging()
    # without a console (pythonw, the exe) unhandled errors would vanish: log them
    sys.excepthook = lambda *exc: log.error("unhandled error", exc_info=exc)
    threading.excepthook = lambda args: log.error(
        "unhandled error in %s", args.thread, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    config = settings.load()
    i18n.set_language(config["language"])
    app = wx.App()
    checker = wx.SingleInstanceChecker("HS80Bridge-" + wx.GetUserId())
    if checker.IsAnotherRunning():
        # a second start (e.g. from the Start menu) only brings the running one forward
        tray.signal_running_instance()
        return 0
    frame = Frame(config)
    if "--tray" in sys.argv:
        frame.speak(tr("say.started_in_tray"))
    else:
        frame.Show()
    log.info("HS80 Bridge %s started", __version__)
    try:
        app.MainLoop()
    finally:
        log.info("stopped")
        logging.shutdown()
    # long iCUE tasks (pairing, firmware) may still run in worker threads: do not wait for them
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
