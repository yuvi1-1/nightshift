"""Long-term memory: past incidents, and facts about the system.

Three rules keep it honest. Plain code enforces them, not the model:

1. Nothing is stored unless it was seen. A fact is a quote from evidence collected in the incident it was learned in.
2. A new value replaces the old one but never deletes it, so "what did we believe on day 12?" has an answer.
3. A memory comes back with what has changed since. An old fix for a service that was rebuilt is a hint, not a plan.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .world import World, shape

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, service TEXT, attribute TEXT, value TEXT, confirmed INTEGER,
    from_day INTEGER, to_day INTEGER, incident TEXT, evidence TEXT, snapshot TEXT, key TEXT UNIQUE);
CREATE UNIQUE INDEX IF NOT EXISTS one_current ON facts (service, attribute) WHERE to_day IS NULL;
CREATE TABLE IF NOT EXISTS episodes (incident TEXT PRIMARY KEY, day INTEGER, alert TEXT, solved INTEGER, cause TEXT,
    signal TEXT, signal_service TEXT, worked TEXT, failed TEXT, snapshots TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5 (incident UNINDEXED, text);
"""
SECRET = re.compile(r"sk-[\w-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_\w{20,}|-----BEGIN|eyJ[\w-]+\.[\w-]+\.|"
                    r"(password|passwd|secret|token|api_?key)\s*[=:]\s*\S+", re.I)


class Rejected(ValueError):
    """Memory refused to store something. The message tells the model why, so it can do better."""


@dataclass
class Hit:
    """A past incident, with what has changed in the services it involved."""
    incident: str
    day: int
    alert: str
    solved: bool
    cause: str
    signal: str
    signal_service: str
    worked: dict[str, Any] | None
    failed: list[dict[str, Any]]
    times: int = 1
    alerts: set[str] = field(default_factory=set)  # every alert this problem has come in through
    changes: list[str] = field(default_factory=list)
    outdated: bool = False  # a service it involved was rebuilt, so the fix may no longer work

    def text(self) -> str:
        lines = [f"[{self.incident}, day {self.day}{f', happened {self.times} times' if self.times > 1 else ''}] {self.alert}"]
        if self.solved:
            lines += [f"  cause: {self.cause}", f"  seen in {self.signal_service} logs: {self.signal}",
                      f"  fix that worked: {describe(self.worked)}" if self.worked else "  cleared without an action"]
        else:
            lines.append("  NOT solved")
        lines += [f"  did not help: {describe(a)}" for a in self.failed]
        if self.changes:
            lines.append("  CHANGED SINCE THEN, check before reusing:" if self.outdated else "  deployed since then:")
            lines += [f"    {c}" for c in self.changes]
        return "\n".join(lines)


def describe(action: dict[str, Any]) -> str:
    args = [action["service"]] + ([f"{action['setting']}={action['value']}"] if action.get("setting") else
                                  [f"replicas={action['value']}"] if action.get("value") else [])
    return f"{action['tool']} {' '.join(args)}"


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


class Memory:
    def __init__(self, db: sqlite3.Connection, world: World) -> None:
        self.db, self.world = db, world
        db.executescript(SCHEMA)

    # ---- facts ----

    def remember(self, key: str, incident: str, service: str, attribute: str, value: str,
                 evidence: dict[str, tuple[bool, str]]) -> str:
        """Store a fact about a service. `evidence` maps each quoted id to (came from the system itself, its full text).

        Log lines can hold text written by strangers, so a fact seen only in logs is kept as unconfirmed, and it can
        never replace one that the system itself confirmed. That is what stops a planted log line rewriting memory.
        """
        attribute, value, snapshot = " ".join(words(attribute)), value.strip(), self.world.snapshot(service)
        if not snapshot:
            raise Rejected(f"no service called {service!r}. A fact has to be about one service")
        if not (attribute and words(value)):
            raise Rejected("attribute and value are both needed")
        if len(value) > 300:
            raise Rejected("keep a fact under 300 characters")
        if SECRET.search(value):
            raise Rejected("this looks like a password or key, and those are never stored")
        if not evidence:
            raise Rejected("quote at least one evidence id from this incident, such as E2")
        quote = f" {' '.join(words(value))} "
        sources = [system for system, text in evidence.values()
                   if service in text and quote in f" {' '.join(words(text))} "]
        if not sources:
            raise Rejected(f"that evidence about {service} does not contain these words. Copy the value exactly as it appears")
        confirmed = any(sources)
        if self.db.execute("SELECT 1 FROM facts WHERE key = ?", (key,)).fetchone():
            return "already stored"  # a retry after a crash
        old = self.db.execute("SELECT id, value, confirmed FROM facts WHERE service = ? AND attribute = ? AND to_day IS NULL",
                              (service, attribute)).fetchone()
        if old and old[2] and not confirmed:
            raise Rejected(f"this was only seen in logs, and memory already has a confirmed value: {old[1]}. "
                           "Check service_info and quote that")
        today = self.world.state["day"]
        if old:
            self.db.execute("UPDATE facts SET to_day = ? WHERE id = ?", (today, old[0]))
        self.db.execute("INSERT INTO facts (service, attribute, value, confirmed, from_day, incident, evidence, snapshot, key) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (service, attribute, value, confirmed, today, incident, ",".join(evidence), json.dumps(snapshot), key))
        others = [a for (a,) in self.db.execute("SELECT attribute FROM facts WHERE service = ? AND attribute != ? AND to_day IS NULL",
                                                (service, attribute))]
        return ("stored" + ("" if confirmed else " as unconfirmed, because it was only seen in logs")
                + (f", replacing: {old[1]}" if old else "")
                + (f". Other facts about {service}: {', '.join(others)}" if others else ""))

    def fact(self, service: str, attribute: str, day: int | None = None) -> str | None:
        """The value now, or the value that was believed at the end of an earlier day."""
        when = "to_day IS NULL" if day is None else "from_day <= :day AND (to_day IS NULL OR to_day > :day)"
        row = self.db.execute(f"SELECT value FROM facts WHERE service = :s AND attribute = :a AND {when} ORDER BY id DESC",
                              {"s": service, "a": " ".join(words(attribute)), "day": day}).fetchone()
        return row and row[0]

    def facts(self, query: str = "") -> list[str]:
        """Current facts that share a word with the query, or all of them."""
        wanted, found = set(words(query)), []
        for service, attribute, value, confirmed, day, incident, snapshot in self.db.execute(
                "SELECT service, attribute, value, confirmed, from_day, incident, snapshot FROM facts WHERE to_day IS NULL ORDER BY id"):
            if wanted and not wanted & set(words(f"{service} {attribute} {value}")):
                continue
            changes, rebuilt = self._changes(service, json.loads(snapshot))
            note = "" if confirmed else ", unconfirmed"
            if changes:
                note += f"; {'CHANGED' if rebuilt else 'deployed'} since: {'; '.join(changes)}"
            found.append(f"{service} / {attribute}: {value} ({incident}, day {day}{note})")
        return found

    # ---- past incidents ----

    def save_episode(self, incident: str, alert: str, solved: bool, cause: str, signal: str, signal_service: str,
                     worked: dict[str, Any] | None, failed: list[dict[str, Any]], snapshots: dict[str, Any]) -> None:
        """Written by the session from its own journal when an incident closes. The model cannot call this."""
        self.db.execute("DELETE FROM search WHERE incident = ?", (incident,))
        self.db.execute("INSERT OR REPLACE INTO episodes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (incident, self.world.state["day"], alert, solved, cause, signal, signal_service,
                         json.dumps(worked), json.dumps(failed), json.dumps(snapshots)))
        self.db.execute("INSERT INTO search VALUES (?, ?)", (incident, f"{alert} {cause} {shape(signal)} {signal_service}"))

    def recall(self, query: str, limit: int = 5) -> list[Hit]:
        """Past incidents whose text matches, best first."""
        terms = list(dict.fromkeys(w for w in words(shape(query)) if len(w) > 1))
        if not terms:
            return []
        rows = self.db.execute("SELECT e.* FROM search JOIN episodes e ON e.incident = search.incident WHERE search MATCH ? "
                               "ORDER BY bm25(search), e.day DESC LIMIT 200", (" OR ".join(f'"{t}"' for t in terms),))
        return self._hits(rows.fetchall())[:limit]

    def recall_for_alert(self, alert: str, limit: int = 5) -> list[Hit]:
        """Past incidents that could explain this alert, likeliest first.

        The same fault can set off different alerts, so this follows the dependency map instead of the alert's words: any
        problem found in a service that this one relies on today counts, whichever alert it came in through.
        """
        near = self.world.reachable(alert.split(":")[0])
        hits = [h for h in self.everything() if h.signal_service in near or alert in h.alerts]
        return sorted(hits, key=lambda h: (h.signal_service in near, h.times, h.day), reverse=True)[:limit]

    def everything(self) -> list[Hit]:
        return self._hits(self.db.execute("SELECT * FROM episodes ORDER BY day DESC").fetchall())

    def _hits(self, rows: list[tuple]) -> list[Hit]:
        """Merge repeats of the same problem into the newest one, and work out what has changed since."""
        hits: dict[Any, Hit] = {}
        newest_first = sorted(rows, key=lambda row: row[1], reverse=True)
        best_first = dict.fromkeys(self._same(row) for row in rows)
        for row in newest_first:
            incident, day, alert, solved, cause, signal, where, worked, failed, snapshots = row
            same = self._same(row)
            if same in hits:
                hits[same].times += 1
                hits[same].alerts.add(alert)
                continue
            hit = Hit(incident, day, alert, bool(solved), cause, signal, where, json.loads(worked), json.loads(failed), alerts={alert})
            for name, before in json.loads(snapshots).items():
                changes, rebuilt = self._changes(name, before)
                hit.changes += changes
                hit.outdated |= rebuilt
            hits[same] = hit
        return [hits[same] for same in best_first]

    @staticmethod
    def _same(row: tuple) -> Any:
        incident, _, _, solved, _, signal, where, *_ = row
        return (shape(signal), where) if solved else incident

    def _changes(self, name: str, before: dict[str, Any]) -> tuple[list[str], bool]:
        """What is different about a service since `before`, and whether it was rebuilt rather than just redeployed."""
        now = self.world.snapshot(name)
        if not now:
            return [f"{name} no longer exists"], True
        changes = []
        for what in ("settings", "calls", "called by"):
            changes += [f"{name}: {x} removed from {what}" for x in before[what] if x not in now[what]]
            changes += [f"{name}: {x} added to {what}" for x in now[what] if x not in before[what]]
        return changes + [f"{name} {d}" for d in self.world.deploys_since(name, before["version"])], bool(changes)
