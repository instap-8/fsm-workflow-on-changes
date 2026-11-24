"""Handlery stanów: `handlers/<workflow>/<state>.py` z funkcją `handle(slug, payload, data)`,
która zwraca `(akcja, payload)`.

Katalog workflow to sama lista stanów - każdy plik w nim to stan, więc kod wspólny trzymaj obok
`handlers/` (np. w `lib/`). Stan, w którym proces czeka na człowieka albo płatność, nie ma pliku.
"""

import importlib
import logging
import sys
from collections.abc import Callable
from pathlib import Path

from . import instap

log = logging.getLogger(__name__)

Handler = Callable[[str, dict | None, dict | None], tuple[str, dict | None]]


def load(directory: Path) -> dict[str, dict[str, Handler]]:
    """Handlery z katalogu, sprawdzone z instancją, zanim worker ruszy. Wszystkie problemy
    naraz w `SystemExit`: plik luzem w `handlers/`, plik, który się nie importuje albo nie ma
    `handle()`, stan, którego workflow nie ma na instancji. Katalog od `_` (`__pycache__`) to
    nie workflow. Gdy instancja nie odpowiada, worker i tak wstaje - zły stan wyjdzie przy
    pierwszym `claim_process`."""
    directory = directory.resolve()
    # Handler importuje kod projektu (`lib/...`) względem katalogu nad `handlers/`.
    sys.path.insert(0, str(directory.parent))

    handlers: dict[str, dict[str, Handler]] = {}
    # Handler luzem nie należy do żadnego workflow, więc nikt by go nie wołał.
    problems = [
        f"{path.name}: poza katalogiem workflow - kod wspólny trzymaj obok handlers/ (np. w lib/)"
        for path in sorted(directory.glob("*.py"))
        if path.stem != "__init__"
    ]
    for path in sorted(directory.glob("*/*.py")):
        workflow, state = path.parent.name, path.stem
        if workflow.startswith("_") or state == "__init__":
            continue
        try:
            handle = getattr(importlib.import_module(f"{directory.name}.{workflow}.{state}"), "handle", None)
        except Exception as error:
            problems.append(f"{workflow}/{state}.py: {type(error).__name__} {error}")
            continue
        if not callable(handle):
            problems.append(f"{workflow}/{state}.py: nie ma funkcji handle()")
            continue
        handlers.setdefault(workflow, {})[state] = handle

    if not handlers and not problems:
        raise SystemExit(f"Nie startuję: {directory} nie ma żadnego handlera")
    problems += unknown_states(handlers)
    if problems:
        raise SystemExit("Nie startuję, popraw handlery:\n  - " + "\n  - ".join(problems))
    return handlers


def unknown_states(handlers: dict[str, dict[str, Handler]]) -> list[str]:
    """Literówka w nazwie pliku nie wyszłaby sama: `claim_process` odmawia tylko, gdy nie zna
    żadnego ze stanów, a zła nazwa wśród dobrych po prostu nic nie znajduje - procesy
    w prawdziwym stanie czekają wtedy bez końca i bez błędu."""
    try:
        rows = instap.get("fsm", "state", {"workflow": f"in.({','.join(handlers)})", "select": "slug,workflow"})
    except instap.InstapError as error:
        log.warning(f"nie sprawdzę stanów na instancji ({error})")
        return []
    known = {(row["workflow"], row["slug"]) for row in rows}
    return [
        f"{workflow}/{state}.py: workflow {workflow} nie ma stanu {state}"
        for workflow, states in handlers.items()
        for state in states
        if (workflow, state) not in known
    ]
