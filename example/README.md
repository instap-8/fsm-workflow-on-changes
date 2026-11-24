# Przykład projektu workflow

Jak wygląda projekt workflow na bibliotece [`fsm-workflow-on-changes`](../README.md):
same handlery stanów i konfiguracja. Workflow - stany, akcje, opóźnienia - jest już
skonfigurowany na instancji; projekt dokłada tylko kod, który worker woła w stanach z handlerem.

```
handlers/
  on_changes_demo/        # katalog = slug workflow
    ocd_new.py            # plik = slug stanu, w nim handle(slug, payload, data) -> (akcja, payload)
    ocd_scheduled.py
.env.example              # adres instancji, klucz API, czasy
requirements.txt          # zależności handlerów (tu żadnych); biblioteka jest w obrazie bazowym
Dockerfile                # obraz bazowy + handlery
```

## Workflow na instancji

```mermaid
stateDiagram-v2
    ocd_new --> ocd_waiting: ocd_accept (worker)
    ocd_waiting --> ocd_scheduled: ocd_approve (człowiek, opóźnienie 20 s)
    ocd_scheduled --> ocd_done: ocd_finish (worker, po wake_at)
```

- `ocd_new` i `ocd_scheduled` mają handlery: worker przyjmuje nowe zgłoszenie i kończy zatwierdzone.
- `ocd_waiting` nie ma handlera - tam proces czeka na człowieka (przycisk akcji na stronie
  procesu w GUI).
- `ocd_approve` ma opóźnienie 20 s: proces odpoczywa, a worker kończy go przy pierwszym
  przeglądzie po `wake_at`.

## Uruchomienie

```bash
cp .env.example .env      # INSTAP_URL i INSTAP_KEY
docker build -t fsm-workflow-on-changes-example . && docker run --rm --env-file .env fsm-workflow-on-changes-example
```

Bez Dockera - biblioteka z tego repo, katalog wyżej:

```bash
python3.13 -m venv .venv && .venv/bin/pip install -e .. -r requirements.txt
set -a && . ./.env && set +a && .venv/bin/python -m fsm_workflow_on_changes
```

Nowy proces `on_changes_demo` worker przyjmuje od razu, gdy instancja ma trasę
`/api/v7/changes`; bez niej przy najbliższym przeglądzie (`POLL_INTERVAL`, domyślnie 60 s).
