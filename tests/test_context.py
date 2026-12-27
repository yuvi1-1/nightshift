import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS

import anthropic
from helpers import FakeClaude, broken

from nightshift import agent, context
from nightshift.session import Session


def long_session(looks: int = 60) -> Session:
    """An incident where the agent reads far more than fits, and tries two wrong fixes on the way."""
    session, world = broken("cert", "bank-gateway")
    names = sorted(world.state["services"])
    for i in range(looks):
        name, args = ("search_logs", {"service": names[i % len(names)]}) if i not in (5, 9) else (
            "restart", {"service": names[0], "evidence": ["E1"]})
        session.journal.add(session.incident, "reply", usage={}, blocks=[
            {"type": "thinking", "thinking": "", "signature": f"sig{i}"}, {"type": "text", "text": f"note {i}"},
            {"type": "tool_use", "id": f"t{i}", "name": name, "input": args}])
        session.call(f"t{i}", name, args)
    return session


def test_a_long_incident_stays_within_budget_and_loses_nothing():
    session = long_session(0)
    budget, names, biggest, restarts = 5000, sorted(session.world.state["services"]), 0, 0
    for i in range(80):
        messages = context.render(session.events(), budget)
        if context.size(messages) > budget:
            session.journal.add(session.incident, "rebased")
            messages, restarts = context.render(session.events(), budget), restarts + 1
        biggest = max(biggest, context.size(messages))
        args = {"service": names[i % len(names)]}
        session.journal.add(session.incident, "reply", usage={}, blocks=[{"type": "tool_use", "id": f"t{i}", "name": "search_logs", "input": args}])
        session.call(f"t{i}", "search_logs", args)
    everything = sum(len(r["text"]) for r in session.results()) // 4
    assert biggest <= budget and restarts >= 3 and everything > 8 * budget
    for r in session.results()[:80]:  # whatever was shortened can still be read back, word for word
        assert session.call(f"again {r['id']}", "reread", {"id": r["id"]})[0] == r["text"]


def test_a_briefing_keeps_every_action_and_the_error_that_matters():
    session = long_session()
    session.journal.add(session.incident, "rebased")
    text = context.render(session.events(), 3000)[0]["content"][0]["text"]
    assert text.count("still firing") == 2 and "earlier steps not listed" in text
    assert "certificate has expired: bank-gateway.internal (x3)" in text
    assert "note 59" in text and session.alert in text


def test_messages_are_valid_and_the_same_every_time():
    session = long_session(20)
    messages = context.render(session.events(), 10**6)
    assert messages == context.render(session.events(), 10**6)
    assert [m["role"] for m in messages] == ["user", "assistant"] * 20 + ["user"]
    for asked, answered in zip(messages[1::2], messages[2::2]):
        assert [b["id"] for b in asked["content"] if b["type"] == "tool_use"] == [b["tool_use_id"] for b in answered["content"]]
    assert messages[1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig0"}  # untouched
    session.journal.add(session.incident, "rebased")
    assert "sig" not in json.dumps(context.render(session.events(), 6000))  # none outlive the history they were signed for


def test_the_agent_loop_works_on_a_small_budget():
    session, _ = broken("cert", "courier-api")
    client = FakeClaude(session, think="s")
    assert agent.work(client, session, budget=2500)["solved"]
    assert any(e.kind == "rebased" for e in session.events())
    assert all(context.size(m) <= 2700 for m in client.seen)  # the cache marker adds a little


def test_replies_that_need_care():
    session, _ = broken("leak", "search")
    use = NS(input_tokens=1, output_tokens=1)
    half = NS(type="tool_use", id="half", name="restart", input={})
    script = [NS(content=[half], stop_reason="max_tokens", usage=use), NS(content=[NS(type="text", text="Hm.")], stop_reason="end_turn", usage=use),
              NS(content=[], stop_reason="refusal", usage=use)]
    client = NS(messages=NS(create=lambda **_: script.pop(0)))
    closed = agent.work(client, session)
    assert not closed["solved"] and closed["reason"] == "the model declined to continue"
    assert [e.data["text"][:12] for e in session.events() if e.kind == "nudge"] == ["Your reply w", "Continue wit"]
    assert not any(r["call"] == "half" for r in session.results())  # a half-written call never runs

    session, _ = broken("leak", "search")
    chatter = NS(messages=NS(create=lambda **_: NS(content=[NS(type="text", text="Thinking about it.")], stop_reason="end_turn", usage=use)))
    assert "no fix after 5 turns" in agent.work(chatter, session, max_turns=5)["reason"]


def test_the_real_sdk_accepts_the_requests_and_its_replies_go_back_unchanged():
    """The real `anthropic` client talks to a fake server, so this covers everything except the model itself."""
    session, _ = broken("leak", "search")
    thinking = {"type": "thinking", "thinking": "", "signature": "abc"}
    asks = [("search_logs", {"service": "search", "contains": "OOMKilled"}), ("restart", {"service": "search", "evidence": ["E1"]}),
            ("resolve", {"cause": "memory leak", "signal": "OOMKilled", "evidence": ["E1"]})]
    sent = []

    class Server(BaseHTTPRequestHandler):
        def do_POST(self):
            sent.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            name, args = asks[len(sent) - 1]
            body = json.dumps({
                "id": "m", "type": "message", "role": "assistant", "model": "x", "stop_reason": "tool_use", "stop_sequence": None,
                "usage": {"input_tokens": 9, "output_tokens": 4, "cache_read_input_tokens": 2, "cache_creation_input_tokens": None},
                "content": [thinking, {"type": "tool_use", "id": f"t{len(sent)}", "name": name, "input": args}]}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = anthropic.Anthropic(api_key="test", base_url=f"http://127.0.0.1:{server.server_port}")
        assert agent.work(client, session)["solved"] and len(sent) == 3
    finally:
        server.shutdown()
    assert sent[2]["messages"][1]["content"][0] == sent[2]["messages"][3]["content"][0] == thinking
    assert sent[2]["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert len(sent[0]["tools"]) == 13 and sent[0]["system"][0]["text"] == agent.SYSTEM
