"""Run the agent through Claude Code (`claude -p`) on your Claude plan, instead of the API with a key.

Claude Code runs the model loop. This module gives it the same instructions and tools through a small MCP server, and
switches off its own tools. Each step still goes through the session and into the journal, so memory, the rules and
recovery work the same way. Only the context budget does not apply, because Claude Code manages that itself.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from . import context
from .agent import MODEL, SYSTEM
from .journal import Journal
from .session import TOOLS, Session
from .world import World

SERVER = "nightshift"


def serve(call: Callable[[str, dict[str, Any]], tuple[str, bool]], stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
    """Minimal MCP server over stdio: one JSON message per line."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        if "id" not in msg or "method" not in msg:
            continue  # notifications need no answer
        method, params = msg["method"], msg.get("params") or {}
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                               "serverInfo": {"name": SERVER, "version": "1.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"]}
                                         for t in TOOLS]}
        elif method == "tools/call":
            text, failed = call(params.get("name", ""), params.get("arguments") or {})
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": failed}
        else:
            reply["error"] = {"code": -32601, "message": f"unknown method {method}"}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()


def work(session: Session, folder: Path, model: str = MODEL, max_turns: int = 30, timeout_s: int = 1200) -> dict[str, Any]:
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("Claude Code is not installed (the `claude` command was not found)")
    session.recover()
    events = session.events()
    prompt = context.briefing(events, 30_000) if len(events) > 1 else context.opening(events)
    args = ["-m", "nightshift.claude_code", str(folder.resolve()), session.incident, "memory" if session.use_memory else "no-memory"]
    servers = {SERVER: {"type": "stdio", "command": sys.executable, "args": args}}
    cmd = [exe, "-p", prompt, "--output-format", "json", "--model", model, "--system-prompt", SYSTEM, "--max-turns", str(max_turns),
           "--no-session-persistence", "--permission-mode", "dontAsk", "--setting-sources", "project", "--tools", "",
           "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": servers}), "--allowedTools", f"mcp__{SERVER}"]
    # Without a key in the environment, Claude Code uses the plan you are signed in with.
    env = {k: v for k, v in os.environ.items() if k not in {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).parents[1]), env.get("PYTHONPATH")]))
    with tempfile.TemporaryDirectory() as empty:  # Claude Code starts in an empty folder
        proc = subprocess.run(cmd, cwd=empty, env=env, capture_output=True, text=True, timeout=timeout_s, stdin=subprocess.DEVNULL)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        out = {"is_error": True, "result": (proc.stdout + proc.stderr).strip()[-300:]}
    session.world.reload()  # the server process changed it
    u = out.get("usage") or {}
    session.journal.add(session.incident, "reply", blocks=[], usage={
        "input": u.get("input_tokens") or 0, "output": u.get("output_tokens") or 0,
        "cache_read": u.get("cache_read_input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0})
    if not session.closed:
        if out.get("is_error") and not str(out.get("subtype", "")).startswith("error_max"):
            raise RuntimeError(f"Claude Code stopped: {out.get('result') or 'unknown error'}. `nightshift resume` continues")
        session.give_up("the model stopped without closing the incident")
    return session.closed or {}


def main() -> None:
    folder, incident, memory = sys.argv[1:]
    journal, world = Journal(Path(folder) / "nightshift.db"), World(Path(folder) / "world.json")
    session = Session(journal, world, incident, use_memory=memory == "memory")
    serve(lambda name, args: session.call(uuid.uuid4().hex, name, args))


if __name__ == "__main__":
    main()
