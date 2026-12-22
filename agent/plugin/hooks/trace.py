#!/usr/bin/env python3
"""Passive trace of a search. As a hook it only appends one event per call to <dir>/<session id>.jsonl; it never
blocks, never prints and always exits 0. <dir> is SPI_TRACE_DIR, else CLAUDE_PLUGIN_DATA/runs.

Nothing is written until the session calls a search tool, unless `spi ask` started it (SPI_ASK). The text of prompts,
reports and answers is kept only for `spi ask` or with SPI_TRACE_PROMPTS=1; otherwise only its length. Outside
`spi ask`, only the plugin's own sub-agents are traced. Files are mode 600.

steps() and mermaid() turn the events into the app's step log ({seq, type, payload, created_at}) and search map.
`python3 trace.py map <file.jsonl>` prints the map.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

PREFIX = "mcp__plugin_sefaria-pageindex_search__"
OURS = "sefaria-pageindex:"
AGENT_TOOLS = ("Agent", "Task")
KEEP = 4000                      # characters of a prompt, report or answer kept in one event


def trace_dir() -> Path:
    if os.environ.get("SPI_TRACE_DIR"):
        return Path(os.environ["SPI_TRACE_DIR"])
    base = os.environ.get("CLAUDE_PLUGIN_DATA") or Path.home() / ".claude/plugins/data/sefaria-pageindex"
    return Path(base) / "runs"


def _text(value) -> str:
    """The text of a tool response, whichever shape the harness hands it in."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_text(v) for v in value)
    if isinstance(value, dict):
        return _text(value.get("content") or value.get("text") or value.get("result") or "")
    return ""


def asked() -> bool:
    return os.environ.get("SPI_ASK") == "1"


def event(payload: dict) -> dict:
    """One trace event from one hook payload, or None for a call that says nothing about the search."""
    name = payload.get("hook_event_name")
    tool = payload.get("tool_name", "")
    args = payload.get("tool_input") or {}
    base = {"at": time.time(), "agent_id": payload.get("agent_id", ""), "agent_type": payload.get("agent_type", "")}

    def out(event_type, **body):
        return dict(base, type=event_type, payload=body)

    ask = asked()
    full = ask or os.environ.get("SPI_TRACE_PROMPTS") == "1"

    def text(key, value):
        value = str(value or "")
        return {key: value[:KEEP]} if full else {"chars": len(value)}

    if name == "UserPromptSubmit":
        return out("question", **text("question", payload.get("prompt")))
    if name in ("SubagentStart", "SubagentStop"):
        if not ask and not str(payload.get("agent_type", "")).startswith(OURS):
            return None
        if name == "SubagentStart":
            return out("agent_started")
        return out("agent_done", **text("report", payload.get("last_assistant_message")))
    if name == "Stop":
        return out("answer", **text("answer", payload.get("last_assistant_message")))
    if tool in AGENT_TOOLS:
        if not ask and not str(args.get("subagent_type", "")).startswith(OURS):
            return None
        kind = str(args.get("subagent_type", "")).split(":")[-1] or "agent"
        call = {"call": payload.get("tool_use_id", ""), "kind": kind, "description": args.get("description", "")}
        if name == "PreToolUse":
            return out(kind if kind in ("librarian", "reader") else "agent", **text("prompt", args.get("prompt")),
                       **call)
        response = payload.get("tool_response")
        child = response.get("agentId", "") if isinstance(response, dict) else ""
        return out("agent_returned", child=child, ok=name == "PostToolUse", **call)
    if not tool.startswith(PREFIX) or name == "PreToolUse":
        return None
    short = tool[len(PREFIX):]
    body = {"tool": short, "args": args, "ok": name == "PostToolUse"}
    try:
        answer = json.loads(_text(payload.get("tool_response")))
        if answer.get("not_found"):
            body["not_found"] = True
        if short == "get_content" and answer.get("text"):
            body["ref"] = answer.get("ref", "")
    except (ValueError, AttributeError):
        pass
    return out("tool", **body)


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.fchmod(fd, 0o600)                                     # also a file an earlier version left readable
    with open(fd, "a", encoding="utf-8") as f:              # one write a row: safe with parallel agents
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def read(path: Path) -> list:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def steps(events: list) -> list:
    """The app's step log: {seq, type, payload, created_at}, in the order the events happened."""
    out = []
    for seq, e in enumerate(events, 1):
        payload = dict(e.get("payload") or {})
        if e.get("agent_id"):
            payload["agent_id"], payload["agent_type"] = e["agent_id"], e.get("agent_type", "")
        created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e.get("at", 0)))
        out.append({"seq": seq, "type": e["type"], "payload": payload, "created_at": created})
    return out


def _label(text: str) -> str:
    return re.sub(r'["\[\]{}|<>]', " ", str(text))[:70].strip() or "-"


def mermaid(events: list) -> str:
    """lead -> each sub-agent -> the scopes it browsed and the refs it read."""
    lines = ["flowchart LR", '  lead["Lead"]']
    agents, named, seen, leaves = {}, {}, set(), {}

    def node(agent_id: str, label: str) -> str:
        if agent_id not in agents:
            agents[agent_id] = f"a{len(agents)}"
            lines.append(f'  {agents[agent_id]}["{_label(label)}"]')
            lines.append(f"  lead --> {agents[agent_id]}")
        return agents[agent_id]

    for e in events:                                         # names first: a sub-agent's calls come before its return
        p = e.get("payload") or {}
        if e["type"] == "agent_returned" and p.get("child"):
            named[p["child"]] = f"{p.get('kind', 'agent')}: {p.get('description', '')}"
    for e in events:
        p = e.get("payload") or {}
        if e["type"] != "tool" or not p.get("ok"):
            continue
        args = p.get("args") or {}
        what = p.get("ref") or (args.get("scope") if p["tool"] == "get_structure" else "")
        if not what:
            continue
        who = e.get("agent_id", "")
        source = node(who, named.get(who) or str(e.get("agent_type", "")).split(":")[-1] or "agent") if who else "lead"
        if what not in leaves:
            leaves[what] = f"n{len(leaves)}"
            lines.append(f'  {leaves[what]}("{_label(what)}")')
        if (source, what) not in seen:
            seen.add((source, what))
            lines.append(f"  {source} --> {leaves[what]}")
    return "\n".join(lines) + "\n"


def main(argv: list) -> int:
    if argv[:1] == ["map"]:
        print(mermaid(read(Path(argv[1]))), end="")
        return 0
    try:
        payload = json.load(sys.stdin)
        row = event(payload)
        if row:
            session = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("session_id", ""))) or "unknown"
            path = trace_dir() / f"{session}.jsonl"
            # the file itself marks a session that has searched
            if asked() or path.exists() or str(payload.get("tool_name", "")).startswith(PREFIX):
                append(path, row)
    except Exception:                                        # a trace never breaks a search
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
