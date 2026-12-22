"""Lean claude call shape and the daily Claude cap (2026-11-29 usage fix)."""
import json
import time

from jobs import runner


def test_claude_command_is_lean_and_splits_input():
    prompt = runner.build_prompt({"rows": [{"ref": "Genesis 1:1"}]})
    cmd, stdin = runner.claude_command("claude-haiku-5-5", prompt)
    assert cmd[:3] == ["claude", "-p", "--model"] and "claude-haiku-5-5" in cmd
    for flag in ("--setting-sources", "--strict-mcp-config", "--tools", "--no-session-persistence", "--effort"):
        assert flag in cmd
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("--setting-sources") + 1] == ""
    sp = cmd[cmd.index("--system-prompt") + 1]
    assert "short summaries" in sp and "INPUT:" not in sp
    assert stdin.startswith("INPUT:\n") and "Genesis 1:1" in stdin
    assert "Genesis 1:1" not in " ".join(cmd)          # the data never goes on argv (E2BIG)


def test_claude_command_without_marker_keeps_prompt_on_stdin():
    cmd, stdin = runner.claude_command("m", "PROMPT")
    assert stdin == "PROMPT" and "--system-prompt" not in cmd


def test_claude_budget_counts_today_from_ledger(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.jsonl"
    today = time.strftime("%Y-%m-%d")
    rows = [{"engine": "haiku", "at": today + "T01:00:00+0200"},
            {"engine": "sonnet", "at": today + "T02:00:00+0200"},
            {"engine": "agy", "at": today + "T03:00:00+0200"},
            {"engine": "haiku", "at": "2000-01-01T01:00:00+0200"}]
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(runner, "ledger_path", lambda *a, **k: ledger)
    monkeypatch.setenv("JOBS_CLAUDE_DAILY_CAP", "3")
    b = runner.ClaudeBudget()
    assert b.take() is True          # 2 used today + 1
    assert b.take() is False         # cap 3 reached
    monkeypatch.setenv("JOBS_CLAUDE_DAILY_CAP", "0")
    assert runner.ClaudeBudget().take() is False


def test_seconds_to_midnight_is_within_a_day():
    assert 60 <= runner.seconds_to_midnight() <= 86460
