"""Working memory: turns the journal into the messages sent to the model, within a budget.

Nothing here is stored. The same journal always gives the same messages, which is why a session can be picked up by a
new process. When the messages outgrow the budget, the conversation starts again from a briefing: every step so far on
one line, and the newest results in full. The model can `reread` anything that was shortened. Starting again, rather
than cutting old messages, also keeps thinking blocks valid, because the API rejects ones whose history was edited.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .journal import Event


def size(messages: list[dict[str, Any]]) -> int:
    """A rough token count: about four characters each."""
    return len(json.dumps(messages)) // 4


def pending(events: list[Event]) -> list[dict[str, Any]]:
    """Tool calls the model asked for that have no result yet."""
    done = {e.data["call"] for e in events if e.kind == "result"}
    last = next((e for e in reversed(events) if e.kind == "reply"), None)
    return [b for b in last.data["blocks"] if b["type"] == "tool_use" and b["id"] not in done] if last else []


def render(events: list[Event], budget: int) -> list[dict[str, Any]]:
    start = max((i for i, e in enumerate(events) if e.kind == "rebased"), default=0)
    results = {e.data["call"]: e.data for e in events if e.kind == "result"}
    first = opening(events) if start == 0 else briefing(events[:start], budget)
    messages: list[dict[str, Any]] = [{"role": "user", "content": [{"type": "text", "text": first}]}]
    for e in events[start:]:
        if e.kind == "reply":
            blocks = e.data["blocks"] or [{"type": "text", "text": "(no reply)"}]
            messages.append({"role": "assistant", "content": blocks})
            answers = [results[b["id"]] for b in blocks if b["type"] == "tool_use" and b["id"] in results]
            if answers:
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": r["call"], "content": _shown(r), "is_error": r["failed"]} for r in answers]})
        elif e.kind == "nudge":
            messages.append({"role": "user", "content": [{"type": "text", "text": e.data["text"]}]})
    return messages


def opening(events: list[Event]) -> str:
    data = events[0].data
    memory = f"\n\n<memory>\nPast incidents and facts that may be related:\n{data['memory']}\n</memory>" if data["memory"] else ""
    return f"<alert>\n{data['alert']}\n</alert>{memory}"


def briefing(events: list[Event], budget: int) -> str:
    """Everything that matters so far, in at most about half the budget."""
    room = budget * 4 // 2  # characters
    results = [e.data for e in events if e.kind == "result"]
    notes = [b["text"].strip() for e in events if e.kind == "reply" for b in e.data["blocks"] if b["type"] == "text" and b["text"].strip()]
    head = opening(events)[:room // 3]
    steps = [step(r) for r in results]
    actions = [s for r, s in zip(results, steps) if "helped" in r]
    while sum(map(len, steps)) > room // 3 and any(s not in actions for s in steps):
        steps.remove(next(s for s in steps if s not in actions))  # drop the oldest looks, never an action
    skipped = len(results) - len(steps)
    full, left = [], room // 3 - 600
    for r in reversed(results):
        if len(r["text"]) > left:
            break
        full.insert(0, _shown(r))
        left -= len(r["text"])
    return "\n\n".join(filter(None, [
        head, "You are already working on this. The conversation was shortened. `reread` gives any result back in full.",
        "<steps_so_far>\n" + (f"({skipped} earlier steps not listed)\n" if skipped else "") + "\n".join(steps) + "\n</steps_so_far>",
        f"<your_last_note>\n{notes[-1][:500]}\n</your_last_note>" if notes else "",
        "<latest_results>\n" + "\n\n".join(full) + "\n</latest_results>" if full else ""]))


def step(r: dict[str, Any]) -> str:
    args = " ".join(str(v) for k, v in r["args"].items() if k != "evidence")[:80]
    lines = [line for line in r["text"].splitlines() if line.strip()] or ["(empty)"]
    if "helped" in r:
        says = r["text"].replace("\n", "; ")
    else:  # for logs, the errors that repeat word for word say more than the first line does
        errors = Counter(line.split(" ERROR ", 1)[1] for line in lines if " ERROR " in line)
        repeated = [f"{e} (x{n})" for e, n in errors.most_common(3) if n > 1]
        once = sum(n == 1 for n in errors.values())
        says = f"{len(lines)} lines, " + " | ".join(repeated + [f"{once} one-off error(s)"] * bool(once)) if errors else lines[0]
    return f"{r['id'] or '-'} {r['tool']} {args}: {'FAILED ' if r['failed'] else ''}{says[:220]}"


def _shown(r: dict[str, Any]) -> str:
    return f"[{r['id']}]\n{r['text']}" if r["id"] else r["text"]
