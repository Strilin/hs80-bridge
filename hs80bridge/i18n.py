"""Interface translations.

Every language is one JSON file in the locales folder. To add a language, copy en.json,
translate the values and keep the keys. English is the fallback for missing keys.
"""

import ctypes
import json
import locale
from pathlib import Path

LOCALES_DIR = Path(__file__).resolve().parent / "locales"
FALLBACK = "en"

_strings: dict = {}
_fallback: dict = {}
_current = FALLBACK


def _read(code: str) -> dict:
    return json.loads((LOCALES_DIR / f"{code}.json").read_text(encoding="utf-8"))


def available() -> dict:
    """Locale code -> the language's own name."""
    return {p.stem: _read(p.stem)["language_name"] for p in sorted(LOCALES_DIR.glob("*.json"))}


def windows_language() -> str:
    lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
    return (locale.windows_locale.get(lcid) or FALLBACK).split("_")[0]


def set_language(code: str) -> str:
    """Activate a language ("auto" follows Windows) and return the code in use."""
    global _strings, _fallback, _current
    if code == "auto":
        code = windows_language()
    if not (LOCALES_DIR / f"{code}.json").is_file():
        code = FALLBACK
    _fallback = _read(FALLBACK)
    _strings = _read(code)
    _current = code
    return code


def current() -> str:
    return _current


def tr(key: str, **values) -> str:
    text = _strings.get(key) or _fallback.get(key) or key
    return text.format(**values) if values else text
