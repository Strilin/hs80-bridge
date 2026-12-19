"""User settings, stored as JSON in %APPDATA%\\HS80Bridge."""

import json
import os
from pathlib import Path

DEFAULTS = {
    "language": "auto",  # "auto" follows Windows, otherwise a locale code such as "en"
    "announce_mic": True,  # speak when the microphone boom is raised or lowered
    "announce_mic_with_icue": True,  # also while iCUE runs (its own voice prompts are unreliable)
    "mute_icue_sounds": False,  # mute iCUE.exe in the Windows volume mixer
    "announce_volume": False,  # speak the volume when the wheel turns (Windows already does)
    "announce_battery_step": 10,  # speak the battery level at every this many percent
    "light_color": "white",  # the logo's colour while we drive the lights (without iCUE)
    "led_off_mic": False,  # lights off while the microphone is on (without iCUE; iCUE has its own)
}


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "HS80Bridge" / "settings.json"


def log_path() -> Path:
    return settings_path().with_name("hs80bridge.log")


def load() -> dict:
    data = dict(DEFAULTS)
    try:
        stored = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(stored, dict):
        data.update({k: v for k, v in stored.items() if k in DEFAULTS})
    return data


def save(data: dict) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
