"""Talking to the headset over USB HID (the vendor protocol is known as "Bragi").

Packets are 64 bytes on Windows; byte 0 is the report id.
  command  02 <index> <op> ...           on the vendor collection FF42/0001
  reply    01 <marker> <op> <status> <data, little-endian>   on the same collection
  event    03 <marker> 01 <prop LE16> <value LE>  (a property changed by itself)
           03 <marker> 02 <1 pressed | 0 released>  (a button; only in software mode)
Ops: 01 set property, 02 get property, 12 keep-alive. Status 00 = ok, 05 = not supported.

Two ways of connecting were measured:
  receiver   PID 0A6B, the headset is index 09, its replies and events carry marker 01,
             the volume wheel is report 0E on the consumer collection 000C/0001
  USB cable  PID 0A69 is the headset itself: index 08, marker 00, volume wheel report 11
  PID 0A6A   the headset on the cable while switched off (charging only)

If iCUE runs, its replies arrive on our handle too, so replies are matched by marker and op,
and reads are repeated until two agree.
"""

import logging
import threading
import time
from dataclasses import dataclass

import hid

log = logging.getLogger(__name__)

VID = 0x1B1C
PID_RECEIVER, PID_CABLE, PID_CABLE_OFF = 0x0A6B, 0x0A69, 0x0A6A

OP_SET, OP_GET, OP_KEEPALIVE = 0x01, 0x02, 0x12
OP_WRITE_LIGHTS, OP_OPEN_LIGHTS = 0x06, 0x0D
STATUS_OK = 0x00

# Properties (values measured on the HS80)
PROP_BRIGHTNESS = 0x02  # 0..1000
PROP_MODE = 0x03  # 1 hardware, 2 software
PROP_SLEEP_ENABLED = 0x0D  # 0 / 1
PROP_SLEEP_TIMEOUT = 0x0E  # milliseconds, 4 bytes
PROP_BATTERY = 0x0F  # tenths of a percent
PROP_BATTERY_STATUS = 0x10  # 1 charging, 2 not charging
PROP_FIRMWARE = 0x13
PROP_MIC_SWITCH = 0xA6  # 1 boom raised (muted), 0 lowered
# Receiver (index 08, marker 00): iCUE's "Mode" = ConsoleHostOperatingSystem; writing it makes the
# receiver restart in the new mode (measured 2026-12-19, iCUE follows it)
PROP_RECEIVER_MODE = 0x78
RECEIVER_PLAYSTATION, RECEIVER_MULTIPOINT = 4, 0

MODE_HARDWARE, MODE_SOFTWARE = 1, 2
BATTERY_CHARGING = 1
KEEPALIVE_INTERVAL = 10.0  # s


@dataclass(frozen=True)
class Link:
    kind: str  # "receiver" or "cable"
    pid: int
    index: int
    marker: int
    volume_report: int


RECEIVER = Link("receiver", PID_RECEIVER, 0x09, 0x01, 0x0E)
CABLE = Link("cable", PID_CABLE, 0x08, 0x00, 0x11)
RECEIVER_UNIT = Link("receiver", PID_RECEIVER, 0x08, 0x00, 0x0E)  # the receiver itself


def find_link():
    """What is plugged in: a Link, "off" (cable, headset switched off) or None."""
    pids = {d["product_id"] for d in hid.enumerate(VID)}
    if PID_RECEIVER in pids:
        return RECEIVER
    if PID_CABLE in pids:
        return CABLE
    if PID_CABLE_OFF in pids:
        return "off"
    return None


class Headset:
    """One open connection. Events are passed to on_event(kind, value) from a reader thread:
    ("property", (prop, value)), ("button", pressed), ("volume", +1 / -1), ("lost", None)."""

    def __init__(self, link: Link, on_event):
        self.link = link
        self.on_event = on_event
        self._cmd = None
        self._inputs = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._keepalive = None
        self.software_mode_owned = False
        self.lights = None  # (logo, status, mic) RGB tuples we show in software mode

    # --- opening and closing -------------------------------------------------------------
    def open(self) -> bool:
        paths = {}
        for d in hid.enumerate(VID, self.link.pid):
            paths[(d["usage_page"], d["usage"])] = d["path"]
        if (0xFF42, 1) not in paths:
            return False
        self._cmd = self._open(paths[(0xFF42, 1)])
        for key in ((0xFF42, 2), (0x000C, 1)):
            if key in paths:
                self._inputs.append(self._open(paths[key]))
        for dev in self._inputs:
            t = threading.Thread(target=self._read_loop, args=(dev,), daemon=True)
            t.start()
            self._threads.append(t)
        return True

    @staticmethod
    def _open(path):
        dev = hid.device()
        dev.open_path(path)
        dev.set_nonblocking(True)
        return dev

    def close(self) -> None:
        """Stop the threads; if we switched the headset to software mode, switch it back."""
        self.stop_keepalive()
        if self.software_mode_owned:
            self.set_mode(MODE_HARDWARE)
            self.software_mode_owned = False
        self._stop.set()
        for t in self._threads:
            t.join(1)
        for dev in [self._cmd, *self._inputs]:
            try:
                if dev:
                    dev.close()
            except Exception:
                pass
        self._cmd, self._inputs = None, []

    # --- incoming reports ------------------------------------------------------------------
    def _read_loop(self, dev):
        while not self._stop.is_set():
            try:
                r = dev.read(64)
            except (OSError, ValueError):
                if not self._stop.is_set():
                    self.on_event("lost", None)
                return
            if r:
                try:
                    self._dispatch(r)
                except Exception:
                    log.exception("bad report %s", bytes(r[:12]).hex(" "))
            else:
                time.sleep(0.01)

    def _dispatch(self, r):
        log.debug("in %s", bytes(r[:12]).hex(" "))
        if r[0] == 0x03 and r[1] == self.link.marker:
            if r[2] == 0x01:
                prop = r[3] | r[4] << 8
                value = r[5] | r[6] << 8 | r[7] << 16 | r[8] << 24
                self.on_event("property", (prop, value))
            elif r[2] == 0x02:
                self.on_event("button", r[3] == 1)
        elif r[0] == self.link.volume_report:
            if r[1] in (1, 2):
                self.on_event("volume", 1 if r[1] == 1 else -1)

    # --- commands --------------------------------------------------------------------------
    def _transact(self, payload, op, timeout=0.5):
        if not self._cmd:
            return None
        with self._lock:
            try:
                while self._cmd.read(64):
                    pass
                self._cmd.write([0x02, self.link.index] + payload + [0] * (62 - len(payload)))
                end = time.time() + timeout
                while time.time() < end:
                    r = self._cmd.read(64)
                    if r and r[0] == 0x01 and r[1] == self.link.marker and r[2] == op:
                        return r
                    if not r:
                        time.sleep(0.003)
            except (OSError, ValueError):
                log.exception("command failed")
        return None

    def get(self, prop: int, size: int = 2):
        """Read a property; None if not supported or no reliable answer."""
        answers = []
        for _ in range(4):
            r = self._transact([OP_GET, prop & 0xFF, prop >> 8], OP_GET)
            if r and r[3] == STATUS_OK:
                answers.append(int.from_bytes(bytes(r[4:4 + size]), "little"))
                if len(answers) >= 2 and answers[-1] == answers[-2]:
                    return answers[-1]
            elif r and r[3] != STATUS_OK and not answers:
                return None
        return answers[-1] if answers else None

    def set(self, prop: int, value: int, size: int = 2) -> bool:
        data = list(int(value).to_bytes(size, "little"))
        r = self._transact([OP_SET, prop & 0xFF, prop >> 8] + data, OP_SET)
        ok = bool(r and r[3] == STATUS_OK)
        log.info("set %02x = %s -> %s", prop, value, "ok" if ok else "failed")
        return ok

    def set_mode(self, mode: int) -> bool:
        return self.set(PROP_MODE, mode)

    def firmware(self):
        r = self._transact([OP_GET, PROP_FIRMWARE, 0], OP_GET)
        if r and r[3] == STATUS_OK:
            return f"{r[4]}.{r[5]}.{r[6]}"
        return None

    # --- software mode (only while iCUE is not running) -------------------------------------
    def take_software_mode(self) -> bool:
        if not self.set_mode(MODE_SOFTWARE):
            return False
        self.software_mode_owned = True
        # In software mode the headset shows only what the computer sends: open the LED
        # endpoint (status 03 = already open, also fine). Measured 2026-12-19, tools/light_test.py.
        r = self._transact([OP_OPEN_LIGHTS, 0x00, 0x01], OP_OPEN_LIGHTS)
        log.info("lights endpoint: %s", None if r is None else r[3])
        if self.lights:
            self._send_lights()
        self._keepalive = threading.Event()
        threading.Thread(target=self._keepalive_loop, args=(self._keepalive,), daemon=True).start()
        return True

    def release_software_mode(self, restore: bool) -> None:
        """restore=False when iCUE takes over (it sets its own mode)."""
        self.stop_keepalive()
        if self.software_mode_owned and restore:
            self.set_mode(MODE_HARDWARE)
        self.software_mode_owned = False

    def stop_keepalive(self):
        if self._keepalive:
            self._keepalive.set()
            self._keepalive = None

    def _keepalive_loop(self, stop):
        while not stop.wait(KEEPALIVE_INTERVAL):
            self._transact([OP_KEEPALIVE], OP_KEEPALIVE)
            if self.lights:
                self._send_lights()

    # --- lights (software mode) --------------------------------------------------------------
    def set_lights(self, logo, status, mic) -> bool:
        """Colours (r, g, b) of the logo, the status LED and the mic LED. Sent only while we own
        software mode; in hardware mode the headset shows its stored effect, under iCUE iCUE's."""
        self.lights = (tuple(logo), tuple(status), tuple(mic))
        if not self.software_mode_owned:
            return False
        ok = self._send_lights()
        log.info("lights logo %s status %s mic %s -> %s", *self.lights, "ok" if ok else "failed")
        return ok

    def _send_lights(self) -> bool:
        logo, status, mic = self.lights
        data = [logo[0], status[0], mic[0], logo[1], status[1], mic[1], logo[2], status[2], mic[2]]
        r = self._transact([OP_WRITE_LIGHTS, 0x00, 0x09, 0x00, 0x00, 0x00] + data, OP_WRITE_LIGHTS)
        return bool(r and r[3] == STATUS_OK)
