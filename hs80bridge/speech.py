"""Speak through the running screen reader, or SAPI when there is none."""

import logging

log = logging.getLogger(__name__)


class Speech:
    def __init__(self):
        self._output = None
        try:
            from accessible_output2.outputs.auto import Auto
            self._output = Auto()
        except Exception:
            log.exception("no speech output available")

    def speak(self, text: str, interrupt: bool = False) -> None:
        if not text:
            return
        log.info("speak: %s", text)  # so that a test report can be checked against the log
        if self._output is None:
            return
        try:
            self._output.speak(text, interrupt=interrupt)
        except Exception:
            log.exception("speech failed")
