"""Kill the agent everywhere it can die, start it again, and check the shop ends up exactly as if nothing had happened."""
import contextlib
import json
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from helpers import FakeClaude, shop

from nightshift import agent
from nightshift.cli import _next
from nightshift.journal import Journal
from nightshift.session import Session
from nightshift.world import World

INCIDENTS = 4


class Killed(BaseException):
    """Not an Exception, so nothing in the code can catch it by accident."""


def rotation(folder: Path, seed: int, on_step=lambda where: None) -> None:
    """Work a rotation from wherever the files say it is. This is all a restarted process knows."""
    journal, world = shop(seed, folder)
    journal.on_step = world.on_step = on_step
    try:
        while (waiting := journal.open_incident()) or world.alerts() or world.state["number"] < INCIDENTS:
            session = Session(journal, world, waiting) if waiting else Session(journal, world, *_next(world))
            agent.work(FakeClaude(session, think="s"), session, budget=4000)
    finally:
        journal.close()


def outcome(folder: Path, seed: int) -> tuple:
    """The whole shop, every step in the journal, and everything remembered."""
    journal, world = shop(seed, folder)
    log = [(i, k, d) for i, k, d in journal.db.execute("SELECT incident, kind, data FROM events ORDER BY seq")]
    memory = [journal.db.execute(f"SELECT * FROM {t} ORDER BY incident").fetchall() for t in ("episodes", "facts")]
    journal.close()
    return world.state, log, memory


def kill_everywhere(tmp_path) -> tuple[list[str], list[str]]:
    """Returns every step there was, and the ones after which the end result was different."""
    steps, differs = [], []
    (tmp_path / "clean").mkdir()
    rotation(tmp_path / "clean", 3, steps.append)
    expected = outcome(tmp_path / "clean", 3)
    assert len(expected[0]["applied"]) == INCIDENTS  # one action for each incident

    for at in range(len(steps)):
        folder, count = tmp_path / str(at), iter(range(10**9))
        folder.mkdir()

        def die(where):
            if next(count) == at:
                raise Killed(where)
        with pytest.raises(Killed):
            rotation(folder, 3, die)
        try:
            rotation(folder, 3)
            same = outcome(folder, 3) == expected
        except Exception:  # it could not even finish
            same = False
        if not same:
            differs.append(steps[at])
    return steps, differs


def test_killed_at_every_step(tmp_path):
    steps, differs = kill_everywhere(tmp_path)
    print(f"\nkilled at each of {len(steps)} steps")
    assert {"act:before", "act:after", "started:after", "closed:before"} <= set(steps) and not differs
    assert outcome(tmp_path / "clean", 3)[2][1]  # facts were stored along the way, so they were covered too


def test_this_test_notices_a_repeated_action(tmp_path, monkeypatch):
    """Plant the bug it exists to catch: a system that does not recognise a repeated request."""
    monkeypatch.setattr(sys.modules[__name__], "INCIDENTS", 2)
    act = World.act
    monkeypatch.setattr(World, "act", lambda self, key, *a: (self.state["applied"].pop(key, None), act(self, key, *a))[1])
    assert set(kill_everywhere(tmp_path)[1]) == {"act:after", "result:before"}


def test_this_test_notices_a_lost_lesson(tmp_path, monkeypatch):
    """Plant another: closing an incident and saving what it taught as two separate steps."""
    monkeypatch.setattr(sys.modules[__name__], "INCIDENTS", 2)
    monkeypatch.setattr(Journal, "together", contextlib.contextmanager(lambda self: (yield)))
    assert kill_everywhere(tmp_path)[1]


@pytest.mark.parametrize("seed", range(10))
def test_killed_again_and_again(tmp_path, seed):
    rng, deaths = random.Random(seed), 0
    for name in ("clean", "killed"):
        (tmp_path / name).mkdir()
    rotation(tmp_path / "clean", seed)

    def die(where):
        if rng.random() < 0.15:
            raise Killed(where)
    while True:
        try:
            rotation(tmp_path / "killed", seed, die)
            break
        except Killed:
            deaths += 1
    assert deaths >= 5 and outcome(tmp_path / "killed", seed) == outcome(tmp_path / "clean", seed)


@pytest.mark.skipif(os.name == "nt", reason="needs SIGKILL")
def test_a_real_process_killed_by_the_system(tmp_path):
    for name in ("clean", "killed"):
        (tmp_path / name).mkdir()
    rotation(tmp_path / "clean", 5)
    code = ("import sys, time; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from test_crash import rotation; "
            "print('up', flush=True); rotation(Path(sys.argv[2]), 5, lambda where: time.sleep(0.004))")
    rng, deaths = random.Random(1), 0
    while True:
        p = subprocess.Popen([sys.executable, "-c", code, str(Path(__file__).parent), str(tmp_path / "killed")], stdout=subprocess.PIPE)
        p.stdout.readline()
        if deaths < 15:
            time.sleep(rng.uniform(0.02, 0.15))
            p.send_signal(signal.SIGKILL)
        code_out = p.wait()
        p.stdout.close()
        if code_out == 0:
            break
        assert code_out == -signal.SIGKILL
        deaths += 1
    assert deaths >= 5 and json.dumps(outcome(tmp_path / "killed", 5)) == json.dumps(outcome(tmp_path / "clean", 5))
