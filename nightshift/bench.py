"""Two benchmarks. `memory` needs no model and tests what memory returns. `live` runs a real model with and without it."""
from __future__ import annotations

import statistics
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .journal import Journal
from .memory import Hit
from .rules import Rules
from .session import Session
from .world import World

KINDS = ("first time", "repeat", "repeat, but the old fix no longer works")


@dataclass
class Row:
    arm: str
    seed: int
    incident: str
    kind: str
    solved: bool
    calls: int   # tool calls until the alert cleared, or all of them if it never did
    wrong: int   # actions that did not clear the alert
    tokens: int = 0


def kind_of(world: World) -> str:
    """Has this same problem happened before, and would the fix from last time still work?"""
    *past, now = world.state["seen"]
    same = [p for p in past if p["kind"] == now["kind"] and (p["service"] == now["service"] or now["kind"] == "cache")]
    return KINDS[0] if not same else KINDS[1] if same[-1]["fix"] == now["fix"] else KINDS[2]


def still_works(hit: Hit, world: World) -> bool:
    """Ground truth for a remembered fix, read from how the simulated shop is set up today."""
    changed, w = world.state["changed"], hit.worked or {}
    if w["tool"] == "scale":
        return "consumers" not in changed
    if w["setting"] == "db_pool":
        return "pool" not in changed
    return w["setting"] != "maxmemory_mb" or "cache" not in changed


def score(arm: str, seed: int, session: Session, kind: str) -> Row:
    results = session.results()
    usage = [e.data["usage"] for e in session.events() if e.kind == "reply"]
    cleared = next((n for n, r in enumerate(results, 1) if r.get("helped")), len(results))
    return Row(arm, seed, session.incident, kind, bool((session.closed or {}).get("solved")), cleared,
               sum(1 for r in results if r.get("helped") is False), sum(sum(u.values()) for u in usage))


def memory(rotations: int, incidents: int) -> str:
    rows: list[Row] = []
    found: dict[str, int] = defaultdict(int)
    for seed in range(rotations):
        for arm in ("no memory", "memory, trusted blindly", "memory, checked first"):
            world, journal = World(seed=seed), Journal()
            journal.db.execute("PRAGMA synchronous = OFF")
            for _ in range(incidents):
                incident, alert = world.next_incident()
                kind, truth = kind_of(world), world.state["seen"][-1]
                session = Session(journal, world, incident, alert, use_memory=arm != "no memory")
                if arm == "memory, checked first":
                    _check_recall(session, kind, truth, found)
                Rules(session, trusting="blindly" in arm).work()
                rows.append(score(arm, seed, session, kind))
                world.hand_over()
            journal.close()
    stale, fresh = found["stale"], found["fresh"]
    return "\n".join([
        f"{rotations:,} simulated rotations of {incidents} incidents. All three agents face the same {rotations * incidents:,} incidents.", "",
        "**What memory returns**", "",
        "| Question | Result |", "|---|---|",
        f"| The same problem was solved before. Is it among the suggestions for the alert? | {_of(found['listed'], found['seen'])} |",
        f"| After reading the error, is it the first result? | {_of(found['first'], found['seen'])} |",
        f"| A remembered fix no longer works. Is it marked as changed? | {_of(found['stale_marked'], stale)} |",
        f"| A remembered fix still works. Is it marked as changed by mistake? | {_of(found['fresh_marked'], fresh)} |", "",
        "**What that does for a fixed set of rules**", "", table(rows)])


def _check_recall(session: Session, kind: str, truth: dict[str, Any], found: dict[str, int]) -> None:
    hits, world = session.memory.recall_for_alert(session.alert), session.world
    for hit in hits:
        works = still_works(hit, world)
        found["fresh" if works else "stale"] += 1
        found["fresh_marked" if works else "stale_marked"] += hit.outdated
    if kind == KINDS[1]:
        found["seen"] += 1
        same = lambda h: h.solved and [h.worked[k] for k in ("tool", "service", "setting")] == truth["fix"] and h.signal_service == truth["service"]  # noqa: E731
        found["listed"] += any(map(same, hits))
        found["first"] += any(map(same, session.memory.recall(world.state["fault"]["signal"] + " " + truth["service"])[:1]))


def live(solve: Callable[[Session], None], rotations: int, incidents: int, say: Callable[[str], None] = print) -> tuple[str, list[Row]]:
    """`solve` works one session to the end with a real model. Both arms see exactly the same incidents."""
    rows = []
    for seed in range(1, rotations + 1):
        for arm in ("no memory", "memory"):
            with tempfile.TemporaryDirectory() as tmp:
                world, journal = World(Path(tmp) / "world.json", seed), Journal(Path(tmp) / "nightshift.db")
                for _ in range(incidents):
                    incident, alert = world.next_incident()
                    session = Session(journal, world, incident, alert, use_memory=arm == "memory")
                    solve(session)
                    rows.append(row := score(arm, seed, session, kind_of(world)))
                    say(f"{arm:10} {incident} {row.kind:12} {'solved' if row.solved else 'NOT solved'} in {row.calls} calls, {row.wrong} wrong")
                    if world.alerts():
                        world.hand_over()
                journal.close()
    return table(rows), rows


def table(rows: list[Row]) -> str:
    out = ["| Incident | Agent | Incidents | Solved | Tool calls to clear the alert, average | Wrong actions per 100 |", "|---|---|---|---|---|---|"]
    for kind in KINDS:
        for arm in dict.fromkeys(r.arm for r in rows):
            if some := [r for r in rows if r.kind == kind and r.arm == arm]:
                out.append(f"| {kind} | {arm} | {len(some):,} | {_of(sum(r.solved for r in some), len(some))} | "
                           f"{statistics.mean(r.calls for r in some):.1f} | {100 * sum(r.wrong for r in some) / len(some):.1f} |")
    return "\n".join(out)


def _of(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}% ({part:,} of {whole:,})" if whole else "none"
