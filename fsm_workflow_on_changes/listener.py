"""Strumień zmian procesów (`/api/v7/changes/fsm/process`) w osobnym wątku."""

import logging
import os
import threading
import time

from . import instap
from .wakeups import Wakeups

log = logging.getLogger(__name__)

# Sekundy przed kolejnymi próbami połączenia, gdy strumień pada raz po raz; dalej co ostatnią.
# Po strumieniu, który działał, liczy się od początku.
RETRY_DELAYS = tuple(float(delay) for delay in os.environ.get("STREAM_RETRY_DELAYS", "1,2,5,10,30").split(","))


class Listener(threading.Thread):
    """Każda zmiana ze strumienia dzwoni w `wakeups` po swoim workflow; nowe połączenie - po
    wszystkich. Gdy strumień nie działa, nasłuch tylko próbuje połączyć się ponownie, a pętla
    workera przegląda całość w swoim rytmie."""

    def __init__(self, query: dict[str, str], wakeups: Wakeups):
        super().__init__(name="changes", daemon=True)
        self.query = query
        self.wakeups = wakeups
        # Nieudane próby z rzędu; zeruje je `ready`, więc po strumieniu, który działał
        # (zwykle kończy się sam po kilkunastu minutach), przerwa liczy się od początku.
        self.failures = 0

    def run(self):
        while True:
            reason = self.listen()
            delay = RETRY_DELAYS[min(self.failures, len(RETRY_DELAYS) - 1)]
            level = logging.INFO if self.failures == 0 else logging.WARNING
            log.log(level, f"strumień zmian: {reason}; ponowię za {delay:g} s")
            time.sleep(delay)
            self.failures += 1

    def listen(self) -> str:
        """Jedno połączenie. Zwraca powód z `end` albo opis, czemu strumień się urwał."""
        try:
            for event, data in instap.changes("fsm", "process", self.query):
                if event == "ready":
                    self.failures = 0
                    log.info("strumień zmian działa")
                    # Zmiany z przerwy już nie przyjdą: worker przejrzy wszystkie workflow.
                    self.wakeups.now()
                elif event in ("insert", "update"):
                    self.wakeups.now(data["workflow"])
                elif event == "end":
                    return data["reason"]
            return "zamknięty bez end"
        except instap.InstapError as error:
            return str(error)
