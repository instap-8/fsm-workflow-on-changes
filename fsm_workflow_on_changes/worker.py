"""Pętla workera: czeka na pracę, bierze proces, woła handler jego stanu i odpowiada przejściem
albo `fail_process`. Na co czeka i czemu tak: README, „Jak czeka na pracę”; czyja jest blokada
procesu: README, „Blokada procesu”.
"""

import logging
import os
import signal
import socket
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from . import handler_files, instap
from .listener import Listener
from .wakeups import Wakeups


class HandlerError(Exception):
    """Handler odmawia z powodem dla człowieka (sytuacja przewidziana, nie błąd w kodzie): proces staje
    z samym komunikatem w `last_error`, bez typu wyjątku i miejsca w kodzie."""

log = logging.getLogger(__name__)

WORKER_ID = f"{socket.gethostname()}_{os.getpid()}"
# Sekundy między przeglądami całości. Przegląd bierze procesy, o których strumień nie powie
# (minął `wake_at`, zdarzenie zginęło, strumień nie działa), więc to zarazem najdłuższe czekanie.
POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "60"))
# Sekundy między znakami życia procesu, który worker trzyma. Blokada wygasa po `lock_timeout`
# workflow bez znaku życia, więc ten limit ma być kilka razy dłuższy.
HEARTBEAT_INTERVAL = float(os.environ.get("HEARTBEAT_INTERVAL", "30"))
# Błąd ląduje w `last_error` procesu - koniec śladu stosu wystarczy.
ERROR_LIMIT = 2000


def run() -> None:
    worker = Worker(handler_files.load(Path("handlers")))
    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    worker.run()


def claimable(handlers: dict[str, dict]) -> dict[str, str]:
    """Procesy, które worker może wziąć: warunki `claim_process` poza `wake_at`. Slug stanu jest
    unikalny w całej instancji, więc lista stanów wystarcza. `workflow` idzie pierwszy, bo
    strumień zmian przekazuje do Realtime pierwszy prosty warunek, a `in` mieści tam do 100
    wartości - workflow jest mniej niż stanów."""
    return {
        "workflow": f"in.({','.join(handlers)})",
        "current_state": f"in.({','.join(state for states in handlers.values() for state in states)})",
        "done": "is.false",
        "locked_by": "is.null",
        "last_error": "is.null",
    }


class Worker:
    def __init__(self, handlers: dict[str, dict[str, handler_files.Handler]]):
        self.handlers = handlers
        self.claimable = claimable(handlers)
        self.wakeups = Wakeups()
        self.listener = Listener({**self.claimable, "select": "workflow"}, self.wakeups)
        # Sprawdzane między procesami, nigdy w środku: handler przerwany w połowie zostawia
        # część roboty bez przejścia.
        self.stopping = False

    def run(self) -> None:
        for workflow, states in self.handlers.items():
            log.info(f"{workflow}: {', '.join(states)}")
        self.listener.start()

        # Start to przegląd całości: procesy z czasu, gdy workera nie było.
        sweep_at = time.monotonic()
        while not self.stopping:
            # Zdarzenie podaje swój workflow i nie odsuwa przeglądu całości - inaczej przy stałym
            # ruchu nie wypadłby nigdy. Przegląd, nie strumień, daje pewność: bierze zgubione
            # zdarzenia i procesy, którym minął `wake_at` (upływ czasu nie zapisuje procesu).
            # Nowe połączenie strumienia prosi o przegląd od razu.
            due = self.wakeups.wait(sweep_at - time.monotonic())
            if due is None:
                due = set(self.handlers)
                sweep_at = time.monotonic() + POLL_INTERVAL
            # Po jednym procesie z każdego workflow na raz, aż wszystkie oddadzą `[]`:
            # pracowity workflow nie zagłodzi reszty.
            while due:
                due = {workflow for workflow in due if self.work(workflow)}
        log.info("worker zatrzymany")

    def stop(self, signum, _frame) -> None:
        self.stopping = True
        self.wakeups.now()
        log.info(f"{signal.Signals(signum).name}: kończę bieżący proces i wychodzę")

    def work(self, workflow: str) -> bool:
        """Bierze i obsługuje jeden proces workflow. False, gdy nie było nic do wzięcia."""
        if self.stopping:
            return False
        try:
            claimed = instap.post(
                "fsm",
                "rpc/claim_process",
                {"p_workflow": workflow, "p_states": list(self.handlers[workflow]), "p_worker_id": WORKER_ID},
            )
        except instap.InstapError as error:
            log.error(f"claim_process {workflow}: {error}")
            return False
        if not claimed:
            return False

        process = claimed[0]
        slug, state = process["process_slug"], process["current_state"]
        # Żeton tej jednej blokady. Instancja sprzed migracji `fsm_lock_expiry` go nie daje: proces
        # idzie wtedy bez znaku życia i kończy się zwykłym przejściem (blokada tam nie wygasa).
        token = process.get("lock_token")
        log.info(f"{slug}: {workflow}/{state}")
        try:
            with heartbeat(slug, token):
                action, payload = checked(self.handlers[workflow][state](slug, process["payload"], process["data"]))
        except Exception as error:
            # Pełny ślad stosu tylko do logu; do `last_error` (widać go w GUI) jedna linia.
            log.error(f"{slug}: {workflow}/{state}", exc_info=error)
            self.fail(slug, token, describe(error))
            return True
        try:
            held = self.finish(slug, token, action, payload)
        except instap.InstapError as error:
            self.fail(slug, token, f"transition {action}: {error}")
            return True

        if held:
            log.info(f"{slug}: {state} -> {action}")
        else:
            log.warning(f"{slug}: {LOCK_LOST}, przejście {action} odrzucone")
        return True

    def finish(self, slug: str, token: str | None, action: str, payload: dict | None) -> bool:
        """Kończy pracę przejściem. Z żetonem robi to `complete_process`: przejście tylko wtedy, gdy
        proces dalej trzyma ta blokada (False, gdy wygasła albo ktoś ją zdjął), w jednej transakcji
        z `wake_at` z payloadu - nim handler odkłada następny przebieg na konkretną chwilę."""
        wake_at = (payload or {}).get("wake_at")
        if token:
            return instap.post(
                "fsm",
                "rpc/complete_process",
                {"p_process": slug, "p_token": token, "p_action": action, "p_payload": payload, "p_wake_at": wake_at},
            )
        instap.post("fsm", "transition", {"process": slug, "action": action, "payload": payload})
        if wake_at:
            self.set_wake_at(slug, wake_at)
        return True

    def fail(self, slug: str, token: str | None, error: str) -> None:
        """Zwalnia proces z błędem w `last_error`. Czeka na „Ponów” w GUI albo przejście z
        zewnątrz - handler działa poza Instapem, więc samo ponowienie powtórzyłoby jego skutki."""
        log.error(f"{slug}: {error}")
        body = {"p_process": slug, "p_worker_id": WORKER_ID, "p_error": error}
        try:
            if instap.post("fsm", "rpc/fail_process", {**body, "p_token": token} if token else body) is False:
                log.warning(f"{slug}: {LOCK_LOST}, błąd nie trafił do procesu")
        except instap.InstapError as e:
            log.error(f"fail_process {slug}: {e}")

    def set_wake_at(self, slug: str, wake_at: str) -> None:
        """`wake_at` z payloadu na instancji bez `complete_process`. Przejście ustawia `wake_at`
        z `delay` akcji, więc nadpisujemy go dopiero po nim. Błąd nie cofa przejścia - proces
        obudzi się wcześniej i handler ustawi termin ponownie."""
        try:
            instap.patch("fsm", "process", {"wake_at": wake_at}, {"slug": f"eq.{slug}"})
        except instap.InstapError as error:
            log.warning(f"{slug}: nie ustawiono wake_at={wake_at}: {error}")


LOCK_LOST = "blokada nie jest już tego workera (wygasła albo ktoś ją zdjął)"


@contextmanager
def heartbeat(slug: str, token: str | None):
    """Na czas pracy handlera wysyła co `HEARTBEAT_INTERVAL` znak życia (`touch_process`): po nim
    baza odróżnia długą pracę od martwego workera. Handlera nie przerywa - gdy blokada przepadła,
    jego wynik odrzuci `complete_process`."""
    if not token:
        yield
        return
    finished = threading.Event()

    def beat() -> None:
        while not finished.wait(HEARTBEAT_INTERVAL):
            try:
                held = instap.post("fsm", "rpc/touch_process", {"p_process": slug, "p_token": token})
            except instap.InstapError as error:
                log.warning(f"{slug}: znak życia nie doszedł: {error}")
                continue
            if not held:
                # Odpowiedź po końcu handlera to nie strata: przejście właśnie zwolniło blokadę.
                if not finished.is_set():
                    log.warning(f"{slug}: {LOCK_LOST}, handler pracuje dalej")
                return

    threading.Thread(target=beat, name=f"heartbeat {slug}", daemon=True).start()
    try:
        yield
    finally:
        finished.set()


def checked(result) -> tuple[str, dict | None]:
    """Handler zwraca `(akcja, payload)`. Inny kształt rozpakowany wprost dałby na procesie
    mylące `too many values to unpack`, więc mówimy, co przyszło. Brak akcji to błąd workflow,
    nie pauza: stan, w którym proces czeka, nie ma handlera."""
    if not isinstance(result, tuple) or len(result) != 2:
        raise TypeError(f"handler zwrócił {type(result).__name__}, oczekiwano (akcja, payload)")
    action, payload = result
    if not isinstance(action, str):
        raise TypeError(f"handler zwrócił akcję {action!r}, oczekiwano nazwy akcji")
    if payload is not None and not isinstance(payload, dict):
        raise TypeError(f"handler zwrócił payload typu {type(payload).__name__}, oczekiwano słownika")
    return action, payload


def describe(error: Exception) -> str:
    """Opis do `last_error`, który widzi człowiek w GUI: przy `HandlerError` sam komunikat handlera,
    przy innym wyjątku jedna linia `Typ: komunikat (plik.py:linia)` - miejsce w kodzie, bez śladu
    stosu (ten idzie do logu)."""
    if isinstance(error, HandlerError):
        return str(error)[:ERROR_LIMIT]
    frames = traceback.extract_tb(error.__traceback__)
    where = f" ({Path(frames[-1].filename).name}:{frames[-1].lineno})" if frames else ""
    return f"{type(error).__name__}: {error}{where}"[:ERROR_LIMIT]
