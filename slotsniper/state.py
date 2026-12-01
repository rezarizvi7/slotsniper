"""Per-target memory of what was open last poll, so we alert on transitions, not every poll."""
from __future__ import annotations

import json
from pathlib import Path

from .extract import Slot


class State:
    def __init__(self, path: Path):
        self.path = path
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.open: dict[str, bool] = data.get("open", {})
        self.booked: list[str] = data.get("booked", [])
        # Every real click, confirmed or not. This is what max_bookings limits.
        self.attempts: list[str] = data.get("attempts", list(self.booked))
        self.page: dict = data.get("page", {})  # what pagewatch remembers between polls

    def newly_open(self, slots: list[Slot]) -> list[Slot]:
        fresh = [s for s in slots if s.available and not self.open.get(s.id)]
        self.open = {s.id: s.available for s in slots}
        return fresh

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"open": self.open, "booked": self.booked, "attempts": self.attempts, "page": self.page}
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
