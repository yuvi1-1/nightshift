"""The journal: an append-only record of everything that happened in each incident.

It is the only place a session keeps its state. The prompt sent to the model is worked out from it, and so is what is
left to do after a crash. Memory lives in the same SQLite file, so a fact and the step that taught it are saved
together or not at all.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Event:
    seq: int
    kind: str  # opened | reply | nudge | started | result | rebased | closed
    data: dict[str, Any]


class Journal:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA synchronous = FULL")  # a saved step survives a power cut
        self.db.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, incident TEXT, kind TEXT, data TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS by_incident ON events (incident, seq)")
        self.on_step: Callable[[str], None] = lambda where: None  # tests crash the process here

    @contextmanager
    def together(self):
        """Everything saved inside this block is saved at once, or not at all."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def add(self, incident: str, kind: str, **data: Any) -> None:
        self.on_step(f"{kind}:before")
        self.db.execute("INSERT INTO events (incident, kind, data) VALUES (?, ?, ?)", (incident, kind, json.dumps(data)))
        if not self.db.in_transaction:
            self.on_step(f"{kind}:after")

    def events(self, incident: str) -> list[Event]:
        rows = self.db.execute("SELECT seq, kind, data FROM events WHERE incident = ? ORDER BY seq", (incident,))
        return [Event(seq, kind, json.loads(data)) for seq, kind, data in rows]

    def open_incident(self) -> str | None:
        """The latest incident that was started and never closed: what a crash leaves behind."""
        row = self.db.execute("SELECT incident FROM events WHERE kind = 'opened' AND incident NOT IN "
                              "(SELECT incident FROM events WHERE kind = 'closed') ORDER BY seq DESC LIMIT 1").fetchone()
        return row and row[0]

    def close(self) -> None:
        self.db.close()
