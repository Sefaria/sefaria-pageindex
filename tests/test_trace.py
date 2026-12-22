import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "agent" / "plugin" / "hooks" / "trace.py"
PREFIX = "mcp__plugin_sefaria-pageindex_search__"

spec = importlib.util.spec_from_file_location("spi_trace", HOOK)
trace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trace)


def agent(name, call="t1", kind="librarian", **extra):
    return dict({"hook_event_name": name, "tool_name": "Agent", "tool_use_id": call, "session_id": "s1",
                 "tool_input": {"subagent_type": f"sefaria-pageindex:{kind}", "description": "find the sugya",
                                "prompt": "look in Berakhot"}}, **extra)


def content(ref, **extra):
    return dict({"hook_event_name": "PostToolUse", "tool_name": PREFIX + "get_content", "session_id": "s1",
                 "tool_input": {"ref": ref},
                 "tool_response": [{"type": "text", "text": json.dumps({"ref": ref, "text": "abc"})}]}, **extra)


def test_agent_calls_become_librarian_and_reader_events():
    for kind in ("librarian", "reader"):
        row = trace.event(agent("PreToolUse", kind=kind))
        assert row["type"] == kind
        assert row["payload"]["description"] == "find the sugya" and row["payload"]["call"] == "t1"
    back = trace.event(agent("PostToolUse", tool_response={"agentId": "a9"}))
    assert (back["type"], back["payload"]["child"], back["payload"]["ok"]) == ("agent_returned", "a9", True)


def test_tool_events_keep_the_ref_and_the_agent():
    row = trace.event(content("Genesis 1:1", agent_id="a9", agent_type="sefaria-pageindex:reader"))
    assert row["type"] == "tool" and row["payload"]["ref"] == "Genesis 1:1" and row["agent_id"] == "a9"
    missing = content("Genesis 99:1")
    missing["tool_response"] = json.dumps({"not_found": True})
    assert trace.event(missing)["payload"]["not_found"] is True


def test_calls_that_say_nothing_are_left_out():
    assert trace.event({"hook_event_name": "PreToolUse", "tool_name": PREFIX + "route", "tool_input": {}}) is None
    assert trace.event({"hook_event_name": "PostToolUse", "tool_name": "Skill", "tool_input": {}}) is None


def test_step_log_has_the_app_envelope_and_the_map_links_agents_to_refs():
    events = [trace.event({"hook_event_name": "UserPromptSubmit", "prompt": "until when?"}),
              trace.event(agent("PreToolUse", kind="reader")),
              trace.event(content("Berakhot 2a:1", agent_id="a9", agent_type="sefaria-pageindex:reader")),
              trace.event(content("Genesis 1:1")),
              trace.event(agent("PostToolUse", kind="reader", tool_response={"agentId": "a9"}))]
    steps = trace.steps(events)
    assert [s["seq"] for s in steps] == [1, 2, 3, 4, 5]
    assert all(set(s) == {"seq", "type", "payload", "created_at"} for s in steps)
    assert [s["type"] for s in steps] == ["question", "reader", "tool", "tool", "agent_returned"]
    drawn = trace.mermaid(events)
    assert drawn.startswith("flowchart LR")
    assert 'a0["reader: find the sugya"]' in drawn and "a0 --> n0" in drawn
    assert 'n1("Genesis 1:1")' in drawn and "lead --> n1" in drawn


def run_hook(payload: str, folder: Path):
    return subprocess.run([sys.executable, str(HOOK)], input=payload, capture_output=True, text=True,
                          env=dict(os.environ, SPI_TRACE_DIR=str(folder)))


def test_the_hook_only_appends_and_never_fails(tmp_path):
    first = run_hook(json.dumps(content("Genesis 1:1")), tmp_path)
    second = run_hook(json.dumps(agent("PreToolUse")), tmp_path)
    broken = run_hook("not json", tmp_path)
    for done in (first, second, broken):
        assert (done.returncode, done.stdout) == (0, "")
    assert [p.name for p in tmp_path.iterdir()] == ["s1.jsonl"]
    assert [e["type"] for e in trace.read(tmp_path / "s1.jsonl")] == ["tool", "librarian"]


def session(folder: Path, payloads: list, **env) -> list:
    """Run the hook once per payload, as the harness does, and read back the session's rows."""
    base = {k: v for k, v in os.environ.items() if k not in ("SPI_ASK", "SPI_TRACE_PROMPTS")}
    for payload in payloads:
        done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(dict(payload, session_id="s1")),
                              capture_output=True, text=True, env=dict(base, SPI_TRACE_DIR=str(folder), **env))
        assert (done.returncode, done.stdout) == (0, "")
    path = folder / "s1.jsonl"
    return trace.read(path) if path.exists() else []


SECRET = "My password is hunter2"
PROMPT = {"hook_event_name": "UserPromptSubmit", "prompt": SECRET}
TALK = [PROMPT, {"hook_event_name": "Stop", "last_assistant_message": SECRET},
        {"hook_event_name": "SubagentStart", "agent_type": "general-purpose"},
        {"hook_event_name": "SubagentStop", "agent_type": "general-purpose", "last_assistant_message": SECRET},
        {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": "/srv/x/secret"}},
        {"hook_event_name": "PreToolUse", "tool_name": "Agent",
         "tool_input": {"subagent_type": "general-purpose", "description": SECRET, "prompt": SECRET}}]


def test_nothing_is_written_before_the_first_search_call(tmp_path):
    assert session(tmp_path, TALK + [agent("PreToolUse")]) == []
    assert list(tmp_path.iterdir()) == []


def test_after_a_search_only_lengths_and_our_agents_are_kept(tmp_path):
    ours = agent("PreToolUse")
    ours["tool_input"]["prompt"] = SECRET
    stop = {"hook_event_name": "SubagentStop", "agent_type": "sefaria-pageindex:reader",
            "last_assistant_message": SECRET}
    rows = session(tmp_path, [content("Genesis 1:1"), *TALK, ours, stop])
    assert [r["type"] for r in rows] == ["tool", "question", "answer", "librarian", "agent_done"]
    assert rows[1]["payload"] == {"chars": len(SECRET)} and rows[1]["at"]
    written = (tmp_path / "s1.jsonl").read_text()
    assert "hunter2" not in written and "/srv/x" not in written
    assert (tmp_path / "s1.jsonl").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("env,first", [({"SPI_ASK": "1"}, "question"), ({"SPI_TRACE_PROMPTS": "1"}, "tool")])
def test_the_text_is_kept_for_spi_ask_or_on_request(tmp_path, env, first):
    payloads = [PROMPT, content("Genesis 1:1"), PROMPT]
    rows = session(tmp_path, payloads, **env)
    assert rows[0]["type"] == first and rows[-1]["payload"] == {"question": SECRET}


def test_hooks_json_runs_only_this_hook():
    hooks = json.loads((HOOK.parent / "hooks.json").read_text())["hooks"]
    commands = {h["command"] for groups in hooks.values() for g in groups for h in g["hooks"]}
    assert commands == {'python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/trace.py'}
    assert {"PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop", "Stop"} <= set(hooks)
