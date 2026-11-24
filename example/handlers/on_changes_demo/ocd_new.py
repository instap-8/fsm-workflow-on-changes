"""Nowe zgłoszenie: worker je przyjmuje i oddaje człowiekowi do zatwierdzenia."""


def handle(slug: str, payload: dict | None, data: dict | None) -> tuple[str, dict | None]:
    return "ocd_accept", {"accepted_by": "worker"}
