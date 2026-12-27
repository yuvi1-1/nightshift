import json
import os
import re
import stat
import sys

import pytest
from helpers import FakeClaude

from nightshift import agent, bench, cli


def test_demo_and_memory_benchmark_need_no_key(capsys):
    assert cli.main(["demo", "--incidents", "3"]) == 0
    assert capsys.readouterr().out.count("=> solved") == 3
    assert cli.main(["bench", "--rotations", "3", "--incidents", "8"]) == 0
    assert "memory, checked first" in capsys.readouterr().out


@pytest.fixture
def fake_api(monkeypatch):
    """The command line with a fake Claude behind the real agent loop. `fail` makes the API go down after some replies."""
    state = {"left": 10**9}

    def solver(a, folder=None):
        def solve(session):
            client = FakeClaude(session)
            real = client.create

            def create(**request):
                state["left"] -= 1
                if state["left"] < 0:
                    raise ConnectionError("API is down")
                return real(**request)
            client.messages.create = create
            return agent.work(client, session)
        return solve
    monkeypatch.setattr(cli, "_solver", solver)
    return state


def test_run_stop_resume_and_look_back(tmp_path, capsys, fake_api):
    where = ["--dir", str(tmp_path)]
    fake_api["left"] = 3
    assert cli.main([*where, "run", "--incidents", "2", "--seed", "3"]) == 1
    assert "nightshift resume" in capsys.readouterr().err
    fake_api["left"] = 10**9
    assert cli.main([*where, "resume"]) == 0
    assert "continuing INC-0001" in capsys.readouterr().out
    assert cli.main([*where, "run"]) == 0
    assert "INC-0002" in capsys.readouterr().out
    cli.main([*where, "resume"])
    cli.main([*where, "show", "INC-0001"])
    cli.main([*where, "memory"])
    out = capsys.readouterr().out
    assert "nothing to resume" in out and "=> solved" in out and "fix that worked" in out


def test_live_benchmark_gives_both_agents_the_same_incidents(fake_api):
    text, rows = bench.live(cli._solver(None), 1, 8, say=lambda line: None)
    without, with_memory = [r for r in rows if r.arm == "no memory"], [r for r in rows if r.arm == "memory"]
    assert [(r.incident, r.kind) for r in without] == [(r.incident, r.kind) for r in with_memory]
    assert all(r.solved and r.tokens for r in rows) and "| repeat | memory |" in text


# Stands in for the `claude` command: starts the MCP server it is given and uses the tools the way Claude Code would.
CLAUDE = r'''
import json, re, subprocess, sys
config = json.loads(sys.argv[sys.argv.index("--mcp-config") + 1])["mcpServers"]["nightshift"]
server = subprocess.Popen([config["command"], *config["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def ask(method, **params):
    server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n"); server.stdin.flush()
    return json.loads(server.stdout.readline())["result"]
def tool(name, **args):
    return ask("tools/call", name=name, arguments=args)["content"][0]["text"]
ask("initialize", protocolVersion="2025-06-18")
assert len(ask("tools/list")["tools"]) == 13 and sys.argv[sys.argv.index("--tools") + 1] == ""
if FAIL:
    tool("search_logs", service="shipping"); server.stdin.close(); server.wait()
    print(json.dumps({"is_error": True, "result": "limit reached"})); sys.exit(1)
log = tool("search_logs", service="shipping", contains="KeyError")
eid, line = re.match(r"\[(E\d+)\]\n(.*)", log).groups()
tool("rollback", service="shipping", evidence=[eid])
tool("resolve", cause="bad deploy", signal=line, evidence=[eid])
server.stdin.close(); server.wait()
print(json.dumps({"is_error": False, "result": "done", "usage": {"input_tokens": 7, "output_tokens": 3}}))
'''


@pytest.mark.skipif(os.name == "nt", reason="uses a shell script as the fake command")
def test_claude_code_uses_the_same_tools_journal_and_recovery(tmp_path, monkeypatch, capsys):
    def install(fail):
        exe = tmp_path / "claude"
        exe.write_text(f"#!{sys.executable}\nFAIL = {fail}\n{CLAUDE}")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    where = ["--dir", str(tmp_path / "state")]
    install(fail=True)
    assert cli.main([*where, "run", "--claude-code", "--seed", "3"]) == 1  # seed 3 starts with a bad deploy of shipping
    assert "limit reached" in capsys.readouterr().err
    install(fail=False)
    assert cli.main([*where, "resume", "--claude-code"]) == 0
    out = capsys.readouterr().out
    assert "=> solved: bad deploy" in out and re.search(r"E1 search_logs .*\n.*E2 search_logs", out)  # both runs, one journal


def test_no_claude_code_is_a_clear_message(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli.main(["--dir", str(tmp_path / "s"), "run", "--claude-code"]) == 1
    assert "not installed" in capsys.readouterr().err
    assert json.loads((tmp_path / "s" / "world.json").read_text())["number"] == 1
