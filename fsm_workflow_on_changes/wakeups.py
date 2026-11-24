"""Które workflow sprawdzić - na tym czeka pętla workera."""

import threading


class Wakeups:
    def __init__(self):
        self._changed = threading.Condition()
        self._due: set[str] = set()
        self._all = False

    def now(self, workflow: str | None = None) -> None:
        """Sprawdź od razu jeden workflow albo, bez nazwy, wszystkie."""
        with self._changed:
            if workflow is None:
                self._all = True
            else:
                self._due.add(workflow)
            self._changed.notify()

    def wait(self, timeout: float) -> set[str] | None:
        """Czeka, aż ktoś zadzwoni albo minie `timeout`. Zwraca workflow do sprawdzenia; None,
        gdy minął czas albo ktoś poprosił o wszystkie. Czas, który już minął, wygrywa
        z zebranymi zdarzeniami: po długiej rundzie pętla zastaje je prawie zawsze, więc przy
        stałym ruchu przegląd całości by przepadał."""
        with self._changed:
            rung = timeout > 0 and self._changed.wait_for(lambda: self._all or self._due, timeout)
            if self._all or not rung:
                self._all = False
                self._due.clear()
                return None
            due, self._due = self._due, set()
            return due
