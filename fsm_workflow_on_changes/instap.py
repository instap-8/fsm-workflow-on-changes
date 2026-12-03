"""Instap API v7: jedyna droga workera do instancji.

Adres instancji w `INSTAP_URL` (np. `https://<instancja>.instap.app`), klucz API konta w `INSTAP_KEY`.
Brama podpisuje kluczem krótki token konta, więc o dostępie rozstrzyga RLS, a rekordy zapisane
przez workera mają `created_by` tego konta. Funkcje rekordów mają nazwy i argumenty jak
`instap.py` w `fsm-worker`, żeby handlery przechodziły bez zmian.
"""

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from urllib.parse import quote

import httpx

# Czasy w sekundach, opisane też w README i `.env.example` przykładu.
# Najdłuższe czekanie na odpowiedź instancji i na połączenie ze strumieniem.
REQUEST_TIMEOUT = float(os.environ.get("REQUEST_TIMEOUT", "30"))
# Strumień zmian wysyła `: ping` co 30 s. Dłuższa cisza znaczy, że połączenie umarło
# (zerwane TCP, ubita funkcja), choć nikt go nie zamknął - a do tej chwili zmiany giną.
STREAM_SILENCE = float(os.environ.get("STREAM_SILENCE", "45"))
# httpx zamyka bezczynne połączenie po 5 s, a worker budzi się co `POLL_INTERVAL`:
# bez tego każde pierwsze żądanie po ciszy płaciłoby za nowe połączenie TLS.
KEEPALIVE = float(os.environ.get("KEEPALIVE", "90"))
# Chwilowe zerwanie połączenia albo przeciążona brama: zapytanie, które da się powtórzyć bez skutków
# ubocznych (`_repeatable`), ponawiamy po tych przerwach, zanim handler dostanie błąd. Bez 500:
# z PostgREST to zwykle trwały błąd zapytania, powtórka nic nie da.
RETRY_DELAYS = (1, 4, 15)
RETRY_STATUS = frozenset({408, 429, 502, 503, 504})
# Ponowienia mieszczą się w tylu sekundach od pierwszej próby: worker obsługuje procesy po kolei.
RETRY_BUDGET = 40


class InstapError(Exception):
    """Błąd API v7 albo sieci."""


def get(context: str, path: str, params: dict | None = None):
    return _send("GET", context, path, params=params)


def post(context: str, path: str, body, params: dict | None = None, headers: dict | None = None):
    return _send("POST", context, path, json=body, params=params, headers=headers)


def patch(context: str, path: str, body, params: dict | None = None, headers: dict | None = None):
    return _send("PATCH", context, path, json=body, params=params, headers=headers)


def delete(context: str, path: str, params: dict | None = None, headers: dict | None = None):
    """Kasuje rekordy pasujące do `params` - bez nich PostgREST odmawia, więc pusty filtr nie
    wyczyści tabeli."""
    return _send("DELETE", context, path, params=params, headers=headers)


def get_all(context: str, path: str, params: dict | None = None, page: int = 1000) -> list:
    """Wszystkie wiersze zapytania: PostgREST oddaje najwyżej `max_rows` naraz, więc czytamy
    stronami w stałej kolejności (domyślnie po slugu)."""
    rows: list = []
    while True:
        batch = get(context, path, {"order": "slug", **(params or {}), "limit": str(page), "offset": str(len(rows))}) or []
        rows += batch
        if len(batch) < page:
            return rows


def item(context: str, definition: str, slug: str, params: dict | None = None) -> dict | None:
    """Jeden rekord po slugu albo None."""
    rows = get(context, definition, {**(params or {}), "slug": f"eq.{slug}", "limit": "1"})
    return rows[0] if rows else None


def insert(context: str, path: str, body):
    return post(context, path, body, headers={"Prefer": "return=representation"})


def upsert(context: str, path: str, body):
    return post(context, path, body, headers={"Prefer": "resolution=merge-duplicates,return=representation"})


def update(context: str, definition: str, slug: str, body) -> dict | None:
    """Zmiana jednego rekordu po slugu; zwraca zapisany wiersz."""
    rows = patch(context, definition, body, {"slug": f"eq.{slug}"}, {"Prefer": "return=representation"})
    return rows[0] if rows else None


def upload_file(context: str, definition: str, item: str, field: str, filename: str, content: bytes, content_type: str) -> dict:
    """Wgrywa plik do pola istniejącego rekordu (`POST /api/v7/files/...`, bez rekordu brama
    odmawia); zwraca opis pliku z jego ścieżką (`path`). Pola nie zmienia - ścieżkę wpisuje wołający."""
    path = "/files/" + "/".join(quote(part, safe="") for part in (context, definition, item, field))
    return _request("POST", path, f"POST {path}", params={"filename": filename}, headers={"Content-Type": content_type}, content=content).json()


def changes(context: str, definition: str, params: dict) -> Iterator[tuple[str, object]]:
    """Strumień zmian rekordów (`GET /api/v7/changes/{context}/{definition}`): pary (zdarzenie,
    dane), aż strumień się skończy. Rzuca `InstapError`, gdy trasa odmówi albo połączenie umrze."""
    where = f"changes {context}/{definition}"
    timeout = httpx.Timeout(REQUEST_TIMEOUT, read=STREAM_SILENCE)
    with _calling(where), _http().stream("GET", f"/changes/{context}/{definition}", params=params, timeout=timeout) as response:
        _check(where, response)
        yield from events(response.iter_lines())


def events(lines: Iterator[str]) -> Iterator[tuple[str, object]]:
    """Server-Sent Events: blok linii `event:` i `data:` kończy pusta linia, a linia od `:` to
    komentarz (ping)."""
    event, data = "message", []
    for line in lines:
        if line.startswith(":"):
            continue
        if line:
            field, _, value = line.partition(":")
            if field == "event":
                event = value.strip()
            elif field == "data":
                data.append(value.removeprefix(" "))
            continue
        if data:
            yield event, json.loads("\n".join(data))
        event, data = "message", []


@cache
def _http() -> httpx.Client:
    return httpx.Client(
        base_url=f"{os.environ['INSTAP_URL'].rstrip('/')}/api/v7",
        headers={"Authorization": f"Bearer {os.environ['INSTAP_KEY']}"},
        timeout=REQUEST_TIMEOUT,
        limits=httpx.Limits(keepalive_expiry=KEEPALIVE),
    )


def _send(method: str, context: str, path: str, **kwargs):
    response = _request(method, f"/rest/{context}/{path}", f"{method} {context}/{path}", **kwargs)
    return response.json() if response.content else None


def _request(method: str, url: str, where: str, **kwargs) -> httpx.Response:
    """Jedno zapytanie z ponowieniami (`RETRY_DELAYS` w `RETRY_BUDGET`); błąd -> `InstapError`
    z `where` w komunikacie."""
    repeatable = _repeatable(method, kwargs.get("headers"))
    started = time.monotonic()
    for delay in (*RETRY_DELAYS, None):
        again = delay is not None and time.monotonic() - started + delay < RETRY_BUDGET
        try:
            with _calling(where):
                response = _http().request(method, url, **kwargs)
        except InstapError as error:
            # Bez połączenia zapytanie nie doszło do serwera, więc wolno powtórzyć każde.
            unsent = isinstance(error.__cause__, (httpx.ConnectError, httpx.ConnectTimeout))
            network = isinstance(error.__cause__, httpx.TransportError)
            if not (again and network and (repeatable or unsent)):
                raise
        else:
            if not (again and repeatable and response.status_code in RETRY_STATUS):
                _check(where, response)
                return response
        time.sleep(delay)


def _repeatable(method: str, headers: dict | None) -> bool:
    """Odczyt, zmiana po slugu, kasowanie i upsert dają ten sam wynik wysłane drugi raz; zwykły POST
    (nowy rekord, przejście, RPC, wgranie pliku) nie."""
    return method in ("GET", "HEAD", "PATCH", "PUT", "DELETE") or "merge-duplicates" in (headers or {}).get("Prefer", "")


@contextmanager
def _calling(where: str):
    try:
        yield
    except httpx.HTTPError as error:
        raise InstapError(f"{where}: {type(error).__name__} {error}") from error


def _check(where: str, response: httpx.Response) -> None:
    if response.is_error:
        response.read()
        raise InstapError(f"{where}: {_reason(response)}")


def _reason(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"{response.status_code} {response.text[:200]}"
    parts = [body.get(key) for key in ("code", "message", "details", "hint")]
    return f"{response.status_code} " + " ".join(str(part) for part in parts if part)
