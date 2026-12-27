"""A stand-in for the model that follows fixed rules. Used by the demo, the crash tests and the memory benchmark.

It recognises a fault when it reads the right log, but does not know where to look. So the only thing that can make it
faster is memory, which is what the benchmark needs to measure. Its results say nothing about how well a model does.
"""
from __future__ import annotations

import re

from .memory import Hit
from .session import Session
from .world import ACTIONS, CAUSES, shape

SIGNS = {
    "pool": re.compile(r"no free database connection after 5s \(pool=(\d+), waiting=(\d+)\)"),
    "cache": re.compile(r"memory is full \(max=\d+mb, needed=(\d+)mb\)"),
    "consumers": re.compile(r"queue is growing: .* (\d+) needed"),
    "cert": re.compile(r"certificate has expired"), "leak": re.compile(r"OOMKilled"), "deploy": re.compile(r"first seen in v\d+"),
}


LIMIT = "limit is set by"


class Rules:
    """`trusting` repeats the fix of the most similar incident straight away, without checking it is the same problem."""

    def __init__(self, session: Session, trusting: bool = False) -> None:
        self.s, self.trusting, self.read = session, trusting, {}
        self.calls, self.cleared = 0, False

    def call(self, name: str, **args) -> tuple[str, str, bool]:
        """Returns (evidence id, text, failed).

        Calls are numbered from the start each time. After a restart, the ones that already ran return their saved
        results, so the rules reach the same point again without doing anything twice.
        """
        text, failed = self.s.call(f"rule-{self.calls}", name, args)
        self.calls += 1
        self.cleared |= name in ACTIONS and text.endswith("alert cleared")
        found = re.match(r"\[(E\d+)\]\n", text)
        return (found[1] if found else ""), text, failed

    def work(self) -> None:
        self.s.recover()
        if self.s.closed:
            return
        for hit in self.s.memory.recall_for_alert(self.s.alert) if self.s.use_memory else []:
            if hit.solved and hit.worked and (self.replay(hit) if self.trusting else self.look(hit.signal_service, hit)):
                return
        for service in self.s.world.reachable(self.s.alert.split(":")[0]):
            if service not in self.read and self.look(service):
                return
        self.call("escalate", reason="no known fault found")

    def look(self, service: str, hit: Hit | None = None) -> bool:
        """Read one service's logs. If a known fault is there, fix it and finish."""
        if service not in self.read:
            if service not in self.s.world.state["services"]:
                return False
            self.read[service] = self.call("search_logs", service=service)[:2]
        eid, text = self.read[service]
        if hit and shape(hit.signal) not in shape(text):
            return False
        kind, found = diagnose(text)
        if not found:
            return False
        if not self.cleared:
            self.fix(kind, service, eid, found)
        return self.finish(kind, eid, text, found)

    def fix(self, kind: str, service: str, eid: str, found: re.Match[str]) -> None:
        if kind in ("cert", "leak", "deploy"):
            self.call({"cert": "rotate_cert", "leak": "restart", "deploy": "rollback"}[kind], service=service, evidence=[eid])
            return
        need, about, (info_id, info, _) = sum(map(int, found.groups())), service, self.call("service_info", service=service)
        setting = {"pool": "db_pool", "cache": "memory", "consumers": "max_replicas"}[kind]
        if kind == "pool" and "pgbouncer" in info:
            info_id, info, _ = self.call("service_info", service="pgbouncer")
            service, setting = "pgbouncer", f"pool_size.{service}"
        full_name = re.search(rf"[\w.-]*{re.escape(setting)}[\w.-]*(?==)", info)
        if full_name:
            self.call("set_config", service=service, setting=full_name[0], value=need, evidence=[info_id])
            if self.s.use_memory and f"{LIMIT}: {full_name[0]} (" not in self.s.events()[0].data["memory"]:
                self.call("remember", service=about, attribute=LIMIT, value=full_name[0], evidence=[info_id])
        else:
            self.call("scale", service=service, replicas=need, evidence=[eid])

    def replay(self, hit: Hit) -> bool:
        w = hit.worked
        if not {w["service"], hit.signal_service} <= set(self.s.world.state["services"]):
            return False
        eid, text, _ = self.call("search_logs", service=hit.signal_service)
        kind, found = diagnose(text)
        value = sum(map(int, found.groups())) if found and found.groups() else w["value"] * 2
        if w["setting"]:
            eid2 = self.call("service_info", service=w["service"])[0]
            self.call("set_config", service=w["service"], setting=w["setting"], value=value, evidence=[eid2])
        else:
            self.call(w["tool"], service=w["service"], evidence=[eid], **({"replicas": value} if w["value"] else {}))
        return bool(found) and self.cleared and self.finish(kind, eid, text, found)

    def finish(self, kind: str, eid: str, text: str, found: re.Match[str]) -> bool:
        line = next(x for x in text.splitlines() if found[0] in x)
        return not self.call("resolve", cause=CAUSES[kind], signal=line, evidence=[eid])[2]


def diagnose(log: str) -> tuple[str, re.Match[str] | None]:
    for kind, sign in SIGNS.items():
        if found := sign.search(log):
            return kind, found
    return "", None
