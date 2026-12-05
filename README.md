# fsm-workflow-on-changes

Biblioteka workera procesów kontekstu `fsm` Instapa. Projekt workflow dokłada tylko
konfigurację i handlery stanów; biblioteka bierze procesy, woła handlery, odpowiada przejściem
albo `fail_process` i **czeka na pracę na strumieniu zmian** `/api/v7/changes`, zamiast
pytać `claim_process` co 2 sekundy jak `fsm-worker`.

Przykład projektu workflow (same handlery i `.env`): [`example/`](example).
Model procesów i API workera: przewodnik „Processes and workers” (`/doc/processes` na instancji,
źródło `gui/packages/knowledge/src/guides/fsm.md`).

## Projekt workflow

```
handlers/
  <workflow>/
    <stan>.py        # def handle(slug, payload, data) -> (akcja, payload)
lib/                 # kod wspólny handlerów (opcjonalnie)
requirements.txt     # zależności handlerów, bez tej biblioteki
Dockerfile           # obraz bazowy + handlery
```

```bash
docker build -t moj-workflow . && docker run --rm --env-file .env moj-workflow
# albo bez Dockera, ta sama wersja co w FROM:
pip install "git+https://github.com/instap-8/fsm-workflow-on-changes@v0.4.1" -r requirements.txt
INSTAP_URL=https://<instancja>.instap.app INSTAP_KEY=instap_... python -m fsm_workflow_on_changes
```

| Zmienna | Domyślnie | Co to |
|---|---|---|
| `INSTAP_URL` | - | adres instancji, bez `/api/v7` |
| `INSTAP_KEY` | - | klucz API konta z rolą `admin` (GUI -> konto -> API Keys) |
| `POLL_INTERVAL` | `60` | sekundy między przeglądami wszystkich workflow; najdłuższe czekanie procesu, gdy strumień nie działa, i spóźnienie po `wake_at` |
| `HEARTBEAT_INTERVAL` | `30` | sekundy między znakami życia procesu, nad którym pracuje handler; `lock_timeout` workflow ma być kilka razy dłuższy |
| `STREAM_SILENCE` | `45` | tyle sekund ciszy na strumieniu (ping co 30 s) znaczy, że połączenie umarło; musi być > 30 |
| `STREAM_RETRY_DELAYS` | `1,2,5,10,30` | przerwy przed kolejnymi próbami połączenia ze strumieniem; dalej co ostatnią |
| `REQUEST_TIMEOUT` | `30` | najdłuższe czekanie na odpowiedź instancji i na połączenie ze strumieniem |
| `KEEPALIVE` | `90` | jak długo trzymać bezczynne połączenie z instancją; dłużej niż `POLL_INTERVAL` |

Wszystkie czasy z opisem: [`example/.env.example`](example/.env.example).

- Każdy plik w katalogu workflow to stan: nazwa pliku = slug stanu. Worker sprawdza je z instancją
  przy starcie i nie wstaje, gdy któregoś nie ma, plik nie ma `handle()` albo leży luzem
  w `handlers/` (kod wspólny idzie do `lib/`). Katalog od `_` to nie workflow - worker go pomija.
- Stan, w którym proces czeka na człowieka albo płatność, **nie ma pliku**. Handler zawsze zwraca
  akcję; wyjątek albo zły zwrot kończy się `fail_process` z opisem w `last_error`. `last_error` widać
  w GUI, więc to jedna linia: przy `raise HandlerError("…")` (sytuacja przewidziana, np. urządzenie nie
  przyjęło polecenia) sam komunikat dla człowieka, przy innym wyjątku `Typ: komunikat (plik.py:linia)`.
  Pełny ślad stosu idzie tylko do logu workera.
- `wake_at` w zwróconym payloadzie odkłada następny przebieg na tę chwilę (po przejściu); worker
  weźmie proces przy pierwszym przeglądzie po niej.
- Handler może pracować dowolnie długo: worker w tym czasie sam daje bazie znak życia
  („Blokada procesu” niżej). Jego skutki poza Instapem mogą się jednak powtórzyć, gdy worker
  padnie w połowie, a workflow ma `lock_timeout` - proces weźmie wtedy następny worker.
- Handler sięga do instancji przez `from fsm_workflow_on_changes import instap`
  (`get`, `get_all`, `post`, `patch`, `delete`, `item`, `insert`, `upsert`, `update`, `upload_file` - jak
  `instap.py` w `fsm-worker`).
  Zapytanie, które da się powtórzyć bez skutków ubocznych (odczyt, zmiana po slugu, kasowanie,
  upsert), klient ponawia po chwilowym błędzie bramy (408, 429, 502-504) albo sieci: po 1, 4 i 15 s.
  Zwykły POST (nowy rekord, przejście, wgranie pliku) - tylko gdy nie doszedł do serwera.
- SIGTERM i Ctrl+C kończą bieżący proces i zatrzymują worker.

## Obraz bazowy

Biblioteka idzie do projektów jako publiczny obraz `ghcr.io/instap-8/fsm-workflow-on-changes:<wersja>`
(amd64 i arm64): Python, zainstalowana paczka, `WORKDIR /app` i `CMD python -m fsm_workflow_on_changes`.
Kluczy nie ma w nim żadnych - adres instancji i klucz API dostaje kontener z `.env` projektu.
Projekt dokłada handlery:

```dockerfile
FROM ghcr.io/instap-8/fsm-workflow-on-changes:0.4.1
COPY requirements.txt .
RUN pip install -r requirements.txt && pip check
COPY . .
```

`requirements.txt` to zależności handlerów, instalowane obok biblioteki - jej samej tam nie ma
(daje ją obraz; wpis `git+https://...` by nie przeszedł, w obrazie nie ma gita). Wersja sprzeczna
z zależnościami biblioteki (np. `httpx<0.27`) pip tylko wypisuje jako ERROR i instaluje dalej;
`pip check` zatrzymuje wtedy build. Projekt bez zależności pomija oba kroki, ale gdy dopisze
`requirements.txt` bez nich, worker nie wstanie: handler zgłosi `ModuleNotFoundError`.

Projekt pinuje dokładną wersję (tagu `latest` nie ma), więc nowa wersja biblioteki nie zmienia
działającego workera, dopóki projekt nie podbije `FROM`.

**Nowa wersja:** podbij `version` w `pyproject.toml`, scal na `main`, wypchnij tag `v<wersja>`.
Workflow [`image.yml`](.github/workflows/image.yml) puszcza testy, sprawdza, czy tag zgadza się
z `pyproject.toml`, i publikuje obraz.

## Blokada procesu

`claim_process` oddaje z procesem **żeton blokady** (`lock_token`), ważny do przejścia albo błędu.
Worker pokazuje go przy każdym kroku:

- podczas pracy handlera osobny wątek woła co `HEARTBEAT_INTERVAL` (30 s) `touch_process` - znak
  życia zapisany w `fsm.process.heartbeat_at`;
- wynik handlera zapisuje `complete_process`: przejście i `wake_at` z payloadu w jednej transakcji,
  tylko gdy proces dalej trzyma ten żeton;
- błąd zapisuje `fail_process` z żetonem.

Gdy workflow ma ustawiony `lock_timeout` (`fsm.workflow`), blokada bez znaku życia przez ten czas
wygasa przy następnym `claim_process`: proces wraca do kolejki i bierze go inny worker z nowym
żetonem, a po `max_attempts` takich podejściach (domyślnie 3) staje z opisem w `last_error`.
Worker, któremu blokada przepadła (zawiesił się, stracił sieć, ktoś zdjął ją w GUI), dowiaduje
się o tym z odpowiedzi `false`: handlera nie przerywa, ale jego wynik jest odrzucany i idzie tylko
do logu. `lock_timeout` ma być kilka razy dłuższy niż `HEARTBEAT_INTERVAL`, a bez niego blokada
nie wygasa i zdejmuje ją człowiek w GUI.

Instancja sprzed migracji `20261204120000_fsm_lock_expiry` nie daje żetonu. Worker pracuje tam jak
do wersji 0.3: bez znaku życia, z przejściem przez `POST fsm/transition` i osobnym zapisem `wake_at`.

## Jak czeka na pracę

Proces zawsze wybiera `claim_process`: w bazie blokuje jeden gotowy proces, najdłużej
czekający, więc kilka workerów nigdy nie weźmie tego samego. Worker decyduje tylko, **kiedy** go
zawołać. Robi to jeden proces z dwoma wątkami:

- **Pętla** (`worker.py`) robi całą pracę: `claim_process`, handler, przejście. Co `POLL_INTERVAL`
  (60 s) **przegląda całość** - `claim_process` dla każdego workflow, aż wszystkie oddadzą `[]`.
  To wystarcza samo: bez strumienia worker działa tak samo, tylko nowy proces czeka do 60 s.
- **Nasłuch** (`listener.py`) tylko czyta strumień `/api/v7/changes` i dzwoni do pętli przez
  `Wakeups` (`wakeups.py`): `now(A)` - w workflow A coś się zmieniło, sprawdź teraz; `now()` -
  sprawdź wszystkie. Pętla śpi w `wait(...)`, aż ktoś zadzwoni albo przyjdzie pora przeglądu.
  Zdarzenia z czasu, gdy pętla obsługuje handler, zbierają się tam jako zbiór nazw - 50 zdarzeń
  jednego workflow to jedna runda. Gdy pora przeglądu już minęła, `wait` oddaje przegląd
  całości, nawet jeśli zdarzenia czekają - zebrane workflow i tak w nim są.

```mermaid
sequenceDiagram
    participant N as Wątek nasłuchu
    participant W as Wakeups
    participant P as Pętla workera
    participant I as Instap

    Note over P,I: 1. start
    P->>I: GET fsm/state - czy stany z nazw plików istnieją
    P-)N: uruchom wątek
    Note over P,I: 2. przegląd całości
    P->>I: claim_process dla każdego workflow, aż wszystkie oddadzą []
    Note over P,W: 3. czekanie
    P->>W: wait(do przeglądu)
    N->>I: GET /api/v7/changes/fsm/process
    Note over N,I: 4. strumień działa
    I-->>N: ready
    N->>W: now() - wszystkie
    W-->>P: wszystkie
    P->>I: przegląd całości
    P->>W: wait(do przeglądu)
    Note over N,I: 5. zdarzenie
    I-->>N: update, workflow A
    N->>W: now(A)
    W-->>P: tylko A
    loop aż claim_process(A) odda []
        P->>I: claim_process(A)
        I-->>P: najstarszy gotowy proces A
        P->>P: handler stanu
        P->>I: POST transition
    end
    P->>W: wait(do przeglądu)
    Note over W,I: 6. pora przeglądu po ciszy, 60 s od poprzedniego
    W-->>P: wszystkie - minął czas
    P->>I: przegląd całości, bierze też procesy po wake_at
    P->>W: wait(do przeglądu)
    Note over N,I: 7. pora przeglądu w trakcie pracy
    I-->>N: update, workflow A
    N->>W: now(A)
    W-->>P: tylko A
    P->>P: handler stanu
    I-->>N: insert, workflow A
    N->>W: now(A) - czeka w zbiorze
    Note over P: handler kończy się po porze przeglądu
    P->>W: wait(czas już minął)
    W-->>P: wszystkie - pora przeglądu wygrywa z czekającym A
    P->>I: przegląd całości, A też w nim jest
    Note over N,I: 8. przerwa w strumieniu
    I--xN: 503, zerwane połączenie albo 45 s ciszy
    Note over P: przeglądy dalej co 60 s
    N->>I: ponowne połączenie po 1, 2, 5, 10, 30 s
    I-->>N: ready
    N->>W: now()
    W-->>P: wszystkie
    P->>I: przegląd całości
```

1. **Start.** Worker sprawdza handlery z instancją (stan z nazwy pliku musi istnieć, plik musi
   mieć `handle()`) i uruchamia nasłuch, nie czekając na niego.
2. **Przegląd całości** od razu - procesy z czasu, gdy workera nie było. Po jednym procesie
   z każdego workflow na zmianę, więc pracowity workflow nie zagłodzi reszty.
3. **Czekanie.** Pętla śpi do zdarzenia, najdłużej do przeglądu - 60 s od poprzedniego.
   Zdarzenia przeglądu nie odsuwają: przy stałym ruchu i tak wypada co 60 s (punkt 7).
4. **`ready`** - strumień działa. Przegląd całości, bo zmiany sprzed połączenia już nie przyjdą.
5. **Zdarzenie** - proces workflow A stał się do wzięcia (nowy, po przejściu, po „Ponów”).
   `claim_process(A)`, aż odda `[]`, czyli wszystkie gotowe procesy A, najstarszy `wake_at`
   pierwszy - nie tylko ten ze zdarzenia. Jedyny przypadek bez przeglądu całości. Strumień pyta
   o warunki `claim_process` poza `wake_at` (`claimable()` w `worker.py`: stan z handlerem,
   niezakończony, bez blokady i błędu), więc przejście w stan bez handlera go nie budzi.
6. **Pora przeglądu po ciszy** - `wait` kończy się z czasem i idzie przegląd całości. Bierze
   procesy, którym minął `wake_at` (upływ czasu nie zapisuje procesu, więc żadne zdarzenie o tym
   nie powie), i to, co strumień zgubił.
7. **Pora przeglądu w trakcie pracy** - zdarzenia z czasu handlera czekają w `Wakeups`, więc po
   długiej rundzie pętla zastaje je prawie zawsze. Gdy pora przeglądu już minęła, `wait` oddaje
   przegląd całości, nie same zebrane workflow. Inaczej przy stałym ruchu w A przegląd by
   przepadał, a proces po `wake_at` w cichym workflow B czekałby do końca ruchu.
8. **Przerwa w strumieniu** - nasłuch łączy się ponownie, a pętla w tym czasie działa na samych
   przeglądach. Po ponownym połączeniu `ready` i przegląd.

SIGTERM i Ctrl+C budzą pętlę jak `now()`; pętla kończy bieżący handler i wychodzi.

Proces gotowy do wzięcia czeka więc najwyżej `POLL_INTERVAL` (60 s), cokolwiek dzieje się ze
strumieniem; przy działającym strumieniu - ułamek sekundy. Bezczynny worker wysyła raz na minutę
po jednym `claim_process` na workflow; dawny `fsm-worker` - co 2 s. Na instancji bez trasy
`/api/v7/changes` nowy proces czeka do minuty; tam, gdzie to za długo (np. SMS zaraz po akcji
użytkownika), ustaw `POLL_INTERVAL=2`.

**Opóźnienia** (`delay` akcji, `wake_at` z handlera) kończą się z dokładnością do przeglądu:
proces po terminie weźmie najbliższy, więc spóźni się najwyżej o `POLL_INTERVAL`. Worker nie liczy
terminów sam - czy minął, rozstrzyga `claim_process` zegarem bazy. Termin przesunięty na teraz (`PATCH wake_at`, np. powiadomienie
sklepu) to zapis procesu, więc przychodzi jako zdarzenie.

Czego przegląd nie załatwi: procesu zablokowanego przez workera, który padł w środku handlera
(`kill -9`, brak pamięci). Blokada nie wygasa sama, bo ponowienie powtórzyłoby skutki handlera
(SMS, płatność); konsola `/status` pokazuje taki proces jako „stuck”. SIGTERM jest bezpieczny -
worker kończy bieżący proces.

| Przerwa w strumieniu | Co się dzieje |
|---|---|
| koniec po ~13 min (`end` `limit`) | ponowne połączenie po 1 s i przegląd po `ready` |
| awaria trasy albo Realtime (503, `end` `interrupted`, zerwane połączenie) | próby po 1, 2, 5, 10, 30 s, dalej co 30 s; do tego czasu same przeglądy |
| połączenie wisi bez zamknięcia | 45 s bez bajtu (ping co 30 s) = zerwanie i jak wyżej |
| trasa nie istnieje na instancji (404) | same przeglądy, ostrzeżenie w logu co 30 s |

Ze strumieniem zmierzone 2026-11-03 na wcześniejszej wersji pętli (trasa uruchomiona
lokalnie): wzięcie nowego procesu 0,5 s po wstawieniu, zawieszone połączenie wykryte po 45 s.

## Testy

```bash
python3.13 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/python -m pytest -q
```

## Przejście z własnej pętli workera

Worker o tym samym kontrakcie handlerów co `fsm-worker` (`handlers/<workflow>/<stan>.py`,
`handle(slug, payload, data)`) może zastąpić własny `worker.py` tą biblioteką bez zmian
w handlerach. Czego tu jeszcze nie ma, bo nikt z tego nie korzysta:

- `FSM_WORKFLOWS` / `FSM_SKIP_WORKFLOWS` (podział workflow między wdrożenia na jednej instancji),
- redakcja logów i `last_error` (lista kluczy z danymi osobowymi) - biblioteka nie loguje
  `payload` ani `data`, ale treść wyjątku handlera trafia do `last_error`,
- kroki wokół przejścia (publikacja wyniku, komunikaty po przejściu).

Dołożyć je przy przenosinach, w miarę potrzeby, jako ogólny mechanizm, nie wyjątek dla jednego
projektu. `POLL_INTERVAL` znaczy tu to samo co w `fsm-worker`, tylko domyślnie 60 s zamiast 2 s -
przed przenosinami na instancję bez `/api/v7/changes` ustaw w `.env` `POLL_INTERVAL=2`.
