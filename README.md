# HS80 Bridge

A screen reader friendly controller for the **CORSAIR HS80 RGB Wireless** headset on Windows.

The maker's program, iCUE, is hard to use with a screen reader: most of its buttons, switches and
sliders have no name. HS80 Bridge offers the headset's settings as ordinary, labelled Windows
controls, and speaks what happens on the headset (microphone mute, battery, sound preset changes)
through the running screen reader (JAWS, NVDA) or, without one, through Windows speech.

**Unofficial accessibility tool. Not affiliated with, endorsed by, or sponsored by CORSAIR.
CORSAIR, iCUE and HS80 are trademarks of CORSAIR MEMORY, Inc.**

Magyar leírás lent: [Magyarul](#magyarul).

## What it can do

Without iCUE (talking to the headset directly, and to the Windows audio system):

- Microphone mute when the boom is raised, and its announcement; microphone volume
- Microphone monitoring (hearing your own voice) on or off, and its level
- Battery level and charging, spoken when they change; a short status on a press of the dial
- Brightness, automatic power off and its delay
- The colour of the lights (logo, microphone LED red while muted, status LED red on low battery),
  and lights off while the microphone is on
- Receiver mode: PlayStation or Multipoint
- Announces when the receiver or the cable is connected or disconnected

With iCUE (through its automation interface and, where there is no other way, its window):

- Sound presets (EQ): choose one, hear its name when the dial switches it, read its ten bands
- Own sound presets: create, copy, rename, delete, set the ten bands
- Mic Boost, iCUE's own voice prompts, iCUE's lights-off-while-the-microphone-is-on switch
- Firmware updates of the headset and the receiver, started only by you, with spoken progress
- Pairing the receiver
- Starting iCUE with Windows, checking for iCUE updates
- If iCUE is missing, the bridge offers to install it (from the official source, with `winget`)
  together with its HS80 support package

The bridge does not change iCUE or ship any of its files. Settings that only iCUE's window offers
are set by opening that page in the background and clicking the control there; this takes a few
seconds, and does not move the mouse or the focus.

## Shortcuts

| Shortcut | Action |
|---|---|
| Ctrl+Alt+Shift+H | Show the window, from any program |
| F1 | User guide |
| F2 | Speak the status |
| Esc | Hide the window to the notification area |

Ctrl+Tab switches between the tabs: General, Sound, Microphone, Headset. **File → Exit** closes
the program; closing the window only hides it.

## Requirements

- Windows 10 or 11
- CORSAIR HS80 RGB Wireless, through its USB receiver or on the USB cable
- iCUE 5 for the sound presets and the features listed under "With iCUE"; the bridge can install it

## Not tested yet

- Pairing: tested up to iCUE's pairing panel; the part after "Start Process" needs the receiver
  and the headset on a cable at the same time, which the test computer could not do.
- Updating iCUE: there was no update to test with.
- The lights: the headset accepts the colours, but no sighted person has looked at them.
- Other CORSAIR headsets: not supported.

Reports are welcome in the Issues.

## Download

Get `HS80Bridge.zip` from the [Releases](../../releases) page, unpack it anywhere and run
`HS80Bridge.exe`. Keep the files of the folder together.

## Running from source

Python 3.10 or newer:

```
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m hs80bridge
```

`build.ps1` makes a standalone program in the `dist` folder (PyInstaller).

## Adding a language

Copy `hs80bridge/locales/en.json` and `hs80bridge/help/en.txt`, name them after the language code
(for example `de.json`, `de.txt`), and translate them. The language then appears in the menu.

## Settings without a control

A few settings have no control in the window. Exit the bridge, edit
`%APPDATA%\HS80Bridge\settings.json`, and start it again:

| Setting | Default | Meaning |
|---|---|---|
| `announce_volume` | `false` | Speak the volume when the dial turns (Windows already does) |
| `announce_battery_step` | `10` | Speak the battery at every this many percent |
| `announce_mic` | `true` | Speak when the microphone is muted or unmuted |
| `announce_mic_with_icue` | `true` | Also while iCUE runs |

## How it works

- `bragi.py` talks to the headset and the receiver over HID.
- `audio.py` uses the Windows audio system: microphone volume and mute, microphone monitoring.
- `icue.py` talks to iCUE's automation interface (sound presets) and reads its preset file.
- `icue_ui.py` reaches the settings that only iCUE's window offers, through UI Automation.
- `icue_setup.py` installs and updates iCUE.

The program connects to the network only when you install or update iCUE (through `winget`). Its
settings and its log are in `%APPDATA%\HS80Bridge`.

Thanks to the [OpenLinkHub](https://github.com/jurkovic-nikola/OpenLinkHub) project, whose
documentation of the headset's protocol helped; no code was taken from it.

## License

MIT, see [LICENSE](LICENSE).

## Magyarul

A HS80 Bridge képernyőolvasóval kezelhető vezérlő a CORSAIR HS80 RGB Wireless fejhallgatóhoz.
A gyári iCUE program gombjainak, kapcsolóinak nagy részét a képernyőolvasó nem tudja megnevezni; ez a
program a fejhallgató beállításait hagyományos, felcímkézett Windows-vezérlőkként adja, és bemondja,
ami a fejhallgatón történik (mikrofon némítása, akkumulátor, hangszínváltás).

- **iCUE nélkül**: mikrofon (némítás, hangerő, monitorozás), akkumulátor és töltés, fényerő, fények,
  automatikus kikapcsolás, a vevőegység üzemmódja.
- **iCUE-val**: hangszínek (EQ) váltása és szerkesztése, Mic Boost, firmware-frissítés, párosítás,
  az iCUE beállításai. Ha az iCUE hiányzik, a program felajánlja a telepítését.
- A felület magyar és angol, a Windows nyelve szerint; a Nyelv menüben váltható.
- A részletes súgó a programban: Súgó menü, Használati útmutató (F1).

Letöltés: a [Releases](../../releases) oldalról a `HS80Bridge.zip`, kicsomagolás után `HS80Bridge.exe`.

Nem hivatalos program, a CORSAIR nem támogatja. A CORSAIR, az iCUE és a HS80 a CORSAIR MEMORY, Inc. védjegyei.
