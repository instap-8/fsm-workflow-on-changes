"""Instap API v7: jedyna droga workera do instancji.

Adres instancji w `INSTAP_URL` (np. `https://<instancja>.instap.app`), klucz API konta w `INSTAP_KEY`.
Brama podpisuje kluczem krótki token konta, więc o dostępie rozstrzyga RLS, a rekordy zapisane
przez workera mają `created_by` tego konta. Funkcje rekordów mają nazwy i argumenty jak
`instap.py` w `fsm-worker`, żeby handlery przechodziły bez zmian.
"""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache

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
    where = f"{method} {context}/{path}"
    with _calling(where):
        response = _http().request(method, f"/rest/{context}/{path}", **kwargs)
    _check(where, response)
    return response.json() if response.content else None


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
