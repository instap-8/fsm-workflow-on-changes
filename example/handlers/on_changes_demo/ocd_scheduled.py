"""Zatwierdzone. Akcja `ocd_approve` ma opóźnienie 20 s, więc worker trafia tu dopiero po
`wake_at` procesu - i kończy go."""


def handle(slug: str, payload: dict | None, data: dict | None) -> tuple[str, dict | None]:
    return "ocd_finish", None
