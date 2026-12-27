"""Shared pieces for the tests: a fake Claude client that follows the rules, and a way to run whole rotations."""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace as NS

from nightshift.journal import Journal
from nightshift.rules import Rules
from nightshift.session import Session
from nightshift.world import ALERTS, World


class Ask(Exception):
    pass


class FakeClaude:
    """Answers like the Messages API, with the next step the rules would take. The agent loop around it is the real one."""

    def __init__(self, session: Session, think: str = "") -> None:
        self.session, self.think, self.seen = session, think, []
        self.messages = NS(create=self.create)

    def create(self, **request) -> NS:
        self.seen.append(request["messages"])
        done = {r["call"] for r in self.session.results()}

        class Saved:  # the session as the rules see it: old calls answer, the first new one is what to ask for
            s, use_memory, memory, world, alert, closed = (self.session, self.session.use_memory, self.session.memory,
                                                           self.session.world, self.session.alert, None)
            recover, events = staticmethod(lambda: None), staticmethod(self.session.events)

            def call(self, call, name, args):
                if call in done:
                    return self.s.call(call, name, args)
                raise Ask(call, name, args)
        try:
            Rules(Saved()).work()
        except Ask as ask:
            call, name, args = ask.args
        content = [NS(type="tool_use", id=call, name=name, input=args)]
        if self.think:
            content.insert(0, NS(type="thinking", thinking="", signature=self.think + call))
        return NS(content=content, stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5))


def shop(seed: int = 1, folder: Path | None = None) -> tuple[Journal, World]:
    return (Journal(folder / "nightshift.db"), World(folder / "world.json", seed)) if folder else (Journal(), World(seed=seed))


def broken(kind: str, service: str, changed: tuple[str, ...] = (), alert: str = "") -> tuple[Session, World]:
    """A session with one chosen fault, instead of whatever the rotation would bring."""
    journal, world = shop()
    for change in changed:
        world._change(change, tidy=True)
    return again(journal, world, kind, service, alert), world


def again(journal: Journal, world: World, kind: str, service: str, alert: str = "") -> Session:
    world.state["number"] += 1
    world.state["day"] += 1
    edge = alert or next(e for e in ALERTS if service in world.reachable(e))
    world.state["alert"] = ALERTS[edge]
    world.state["fault"] = world.state["logged"] = world._fault(kind, service, random.Random(1))
    return Session(journal, world, f"INC-{world.state['number']:04d}", world.state["alert"])
