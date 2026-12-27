"""The `nightshift` command."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import agent, bench
from .context import step
from .journal import Journal
from .memory import Memory
from .rules import Rules
from .session import Session
from .world import World


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="nightshift", description="An on-call agent that remembers past incidents.")
    p.add_argument("--dir", type=Path, default=Path(".nightshift"), help="where memory and the simulated shop are kept")
    sub = p.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo", help="watch fixed rules work a rotation. No key, no model")
    run = sub.add_parser("run", help="let Claude work the next incidents")
    resume = sub.add_parser("resume", help="continue an incident that was interrupted")
    show = sub.add_parser("show", help="print every step of an incident")
    show.add_argument("incident")
    mem = sub.add_parser("memory", help="what it remembers")
    mem.add_argument("query", nargs="*", default=[])
    ben = sub.add_parser("bench", help="measure memory. Without --live it needs no model")
    ben.add_argument("--live", action="store_true", help="run a real model with and without memory")
    ben.add_argument("--rotations", type=int)
    ben.add_argument("--out", type=Path, help="write the results to this file, and each incident beside it as JSON")
    for cmd, n in ((demo, 3), (run, 1), (ben, None)):
        cmd.add_argument("--incidents", type=int, default=n)
    for cmd, seed in ((demo, 3620), (run, 1)):  # 3620: a fault, the same one behind another alert, then again after a rebuild
        cmd.add_argument("--seed", type=int, default=seed, help="which shop history to simulate, when starting a new one")
    for cmd in (run, resume, ben):
        cmd.add_argument("--claude-code", action="store_true", help="use your Claude plan through Claude Code, not an API key")
        cmd.add_argument("--model", default=agent.MODEL)
    for cmd in (run, resume):
        cmd.add_argument("--ask", action="store_true", help="ask you before every action")
    a = p.parse_args(argv)

    if a.command == "bench":
        return _bench(a)
    if a.command == "demo":
        journal, world = Journal(), World(seed=a.seed)
        for _ in range(a.incidents):
            session = Session(journal, world, *world.next_incident())
            Rules(session).work()
            _print(session)
        return 0

    a.dir.mkdir(parents=True, exist_ok=True)
    world = World(a.dir / "world.json", getattr(a, "seed", 1))
    journal = Journal(a.dir / "nightshift.db")
    if a.command == "memory":
        memory, query = Memory(journal.db, world), " ".join(a.query)
        hits = memory.recall(query) if query else memory.everything()
        print("\n".join([h.text() for h in hits] + memory.facts(query)) or "nothing yet")
        return 0
    if a.command == "show":
        _print(Session(journal, world, a.incident)) if journal.events(a.incident) else print(f"no incident {a.incident}")
        return 0

    if a.claude_code and a.ask:
        p.error("--ask needs a terminal, so it only works with an API key")
    approve = (lambda action: input(f"  allow {action}? [y/N] ").strip().lower() == "y") if a.ask else None
    waiting = journal.open_incident()
    if a.command == "resume" and not waiting:
        print("nothing to resume")
        return 0
    try:
        solve = _solver(a, a.dir)
        for _ in range(1 if a.command == "resume" else a.incidents):
            if waiting:
                print(f"continuing {waiting}")
                session, waiting = Session(journal, world, waiting, approve=approve), None
            else:
                session = Session(journal, world, *_next(world), approve=approve)
            solve(session)
            _print(session)
            if world.alerts():
                world.hand_over()
    except (Exception, KeyboardInterrupt) as e:
        print(f"stopped: {type(e).__name__}: {e}\nNothing is lost. `nightshift resume` continues from the last step.", file=sys.stderr)
        return 1
    return 0


def _next(world: World) -> tuple[str, str]:
    """The next incident, or the one that was already firing if the process died before the agent opened it."""
    return (f"INC-{world.state['number']:04d}", world.state["alert"]) if world.alerts() else world.next_incident()


def _solver(a: argparse.Namespace, folder: Path | None = None):
    if a.claude_code:
        from . import claude_code
        return lambda s: claude_code.work(s, folder or s.world.path.parent, a.model)
    import anthropic
    client = anthropic.Anthropic(max_retries=5)
    return lambda s: agent.work(client, s, a.model)


def _bench(a: argparse.Namespace) -> int:
    if a.live:
        text, rows = bench.live(_solver(a), a.rotations or 1, a.incidents or 12)
    else:
        text, rows = bench.memory(a.rotations or 1000, a.incidents or 20), []
    print("\n" + text)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
        if rows:
            a.out.with_suffix(".json").write_text(json.dumps([asdict(r) for r in rows], indent=1), encoding="utf-8")
    return 0


def _print(session: Session) -> None:
    closed, results = session.closed, session.results()
    print(f"\n{session.incident}  {session.alert}")
    memory = session.events()[0].data["memory"]
    if memory and memory != "nothing relevant":
        print("  remembers:")
        print("\n".join(f"  | {line}" for line in memory.splitlines()))
    for r in results:
        print(f"  {step(r)}")
    if closed:
        print(f"  => {'solved: ' + closed['cause'] if closed['solved'] else 'handed over: ' + closed['reason']} ({len(results)} tool calls)")


if __name__ == "__main__":
    sys.exit(main())
