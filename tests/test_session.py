import pytest
from helpers import again, broken

from nightshift.rules import Rules
from nightshift.session import MAX_ACTIONS, Session


def test_memory_alone_can_not_justify_an_action():
    session, world = broken("leak", "pricing")
    Rules(session).work()
    session = again(session.journal, world, "leak", "pricing")
    assert "fix that worked: restart pricing" in session.events()[0].data["memory"]
    session.call("r", "recall", {"query": "OOMKilled pricing"})
    session.call("a", "check_alerts", {})
    for evidence, why in (([], "not allowed yet"), (["INC-0001"], "no result"), (["E1"], "not allowed yet")):
        text, failed = session.call(f"x{why}{evidence}", "restart", {"service": "pricing", "evidence": evidence})
        assert failed and why in text
    assert world.alerts() and not any(e.kind == "started" for e in session.events())
    session.call("l", "search_logs", {"service": "pricing"})
    assert session.call("go", "restart", {"service": "pricing", "evidence": ["E2"]})[0].endswith("alert cleared")


def test_evidence_must_be_about_the_service_and_show_the_setting():
    session, _ = broken("pool", "payments", changed=("pool",))
    session.call("1", "service_info", {"service": "search"})
    session.call("2", "service_info", {"service": "payments"})
    assert "involve payments" in session.call("3", "restart", {"service": "payments", "evidence": ["E1"]})[0]
    old_fix = {"service": "payments", "setting": "db_pool", "value": 90, "evidence": ["E2"]}  # moved to pgbouncer since
    assert "does not show a setting called db_pool" in session.call("4", "set_config", old_fix)[0]


def test_only_the_alerts_decide_when_it_is_over():
    session, _ = broken("cert", "bank-gateway")
    text, _ = session.call("1", "search_logs", {"service": "bank-gateway", "contains": "certificate"})
    signal = text.splitlines()[1]
    done = {"cause": "expired certificate", "signal": signal, "evidence": ["E1"]}
    assert session.call("2", "resolve", done)[1]  # still firing
    assert session.call("3", "restart", {"service": "bank-gateway", "evidence": ["E1"]})[0].startswith("[E2]")
    assert session.call("4", "rotate_cert", {"service": "bank-gateway", "evidence": ["E1"]})[0].endswith("alert cleared")
    assert "copied exactly" in session.call("5", "resolve", {**done, "signal": "certificate problem"})[0]
    assert session.call("6", "resolve", done) == ("accepted", False)
    assert session.call("7", "restart", {"service": "bank-gateway", "evidence": ["E1"]}) == ("skipped: this incident is closed", True)
    hit = session.memory.everything()[0]
    assert (hit.worked["tool"], [f["tool"] for f in hit.failed]) == ("rotate_cert", ["restart"])
    assert hit.signal == "certificate has expired: bank-gateway.internal"  # without the time and service in front


def test_repeating_a_call_returns_the_saved_result():
    session, world = broken("deploy", "cart")
    session.call("1", "search_logs", {"service": "cart"})
    first = session.call("2", "rollback", {"service": "cart", "evidence": ["E1"]})
    version = world.service("cart")["version"]
    assert session.call("2", "rollback", {"service": "cart", "evidence": ["E1"]}) == first
    assert world.service("cart")["version"] == version


def test_limits_and_approval():
    session, world = broken("leak", "search")
    session.call("log", "search_logs", {"service": "search"})
    for i in range(MAX_ACTIONS):
        session.call(f"a{i}", "rollback", {"service": "search", "evidence": ["E1"]})
    assert "Call escalate" in session.call("last", "restart", {"service": "search", "evidence": ["E1"]})[0]
    session.call("end", "escalate", {"reason": "rollbacks do not help"})
    assert not session.closed["solved"] and "NOT solved" in session.memory.everything()[0].text()

    asked = []
    session = Session(session.journal, world, "INC-9999", world.state["alert"], approve=lambda a: bool(asked.append(a)))
    session.call("log", "search_logs", {"service": "search"})
    assert session.call("a", "restart", {"service": "search", "evidence": ["E1"]}) == ("a person declined this action", True)
    assert asked == ["restart search"] and world.alerts()


@pytest.mark.parametrize("name, args, says", [
    ("service_info", {"service": "nope"}, "no service called"), ("search_logs", {}, "missing argument"),
    ("fly", {}, "unknown tool"), ("reread", {"id": "E9"}, "no result"),
    ("scale", {"service": "cart", "replicas": -1, "evidence": ["E1"]}, "at least 1"),
])
def test_mistakes_come_back_as_errors_the_model_can_read(name, args, says):
    session, _ = broken("deploy", "cart")
    text, failed = session.call("1", name, args)
    assert failed and says in text


def test_with_memory_off_nothing_is_read_or_written():
    session, world = broken("leak", "search")
    Rules(session).work()
    world.next_incident()
    off = Session(session.journal, world, "INC-0500", world.state["alert"], use_memory=False)
    assert off.events()[0].data["memory"] == "" and "switched off" in off.call("1", "recall", {"query": "OOMKilled"})[0]
    Rules(off).work()
    assert off.closed["solved"] and len(session.memory.everything()) == 1
