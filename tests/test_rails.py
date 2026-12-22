import asyncio
import json
from pathlib import Path

import pytest

from runner import rails as r
from runner import sdk

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "agent" / "plugin"


def agent_call(kind="reader", **extra):
    return dict({"tool_name": "Agent", "tool_input": {"subagent_type": f"sefaria-pageindex:{kind}"}}, **extra)


def denied(answer):
    return answer.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_limits_default_and_from_the_environment():
    assert r.limits_from_env({}) == r.Limits(250, 20.0, 8, 600.0)
    assert r.limits_from_env({"SPI_MAX_USD": "2.5"}, max_turns=None).max_usd == 2.5
    assert r.limits_from_env({}, max_turns=3).max_turns == 3
    for bad in ("free", "0", "-1"):
        with pytest.raises(ValueError):
            r.limits_from_env({"SPI_MAX_USD": bad})


def test_one_ledger_adds_every_model_call():
    ledger = r.Ledger(1.0)
    ledger.add("search", 0.8)
    ledger.add("quote_reread", 0.3)
    assert ledger.total == pytest.approx(1.1) and ledger.remaining == 0.0


def test_no_more_than_eight_sub_agents_at_once():
    rails = r.Rails(r.Limits())

    async def go():
        answers = [await rails.pre_tool(agent_call(), f"t{i}", None) for i in range(10)]
        assert [denied(a) for a in answers] == [False] * 8 + [True] * 2
        await rails.post_tool(agent_call(), "t0", None)
        assert not denied(await rails.pre_tool(agent_call(), "t10", None))

    asyncio.run(go())
    assert rails.peak == 8 and len(rails.spawned) == 9


def test_only_our_agents_and_only_from_the_lead():
    rails = r.Rails(r.Limits())

    async def go():
        assert denied(await rails.pre_tool(agent_call("general-purpose"), "a", None))
        assert denied(await rails.pre_tool(agent_call("reader", agent_id="x"), "b", None))
        assert not denied(await rails.pre_tool(agent_call("librarian"), "c", None))
        assert not denied(await rails.pre_tool({"tool_name": "Skill", "tool_input": {}}, "d", None))

    asyncio.run(go())


def test_the_agent_files_give_no_sub_agent_the_agent_tool():
    for path in (PLUGIN / "agents").glob("*.md"):
        tools = next(ln for ln in path.read_text().splitlines() if ln.startswith("tools:"))
        names = [t.strip() for t in tools.removeprefix("tools:").split(",")]
        assert names and all(n.startswith(r.TOOL_PREFIX) for n in names), path.name
        if path.stem == "librarian":
            assert r.TOOL_PREFIX + "get_content" not in names


def test_the_plugin_names_only_registry_tools_and_the_lead_is_told_each():
    from search.registry import BY_NAME
    for path in (PLUGIN / "agents").glob("*.md"):
        line = next(ln for ln in path.read_text().splitlines() if ln.startswith("tools:"))
        assert {t.strip().removeprefix(r.TOOL_PREFIX) for t in line[6:].split(",")} <= set(BY_NAME)
    skill = (PLUGIN / "skills" / "search" / "SKILL.md").read_text()
    assert all(f"`{name}`" in skill for name in BY_NAME)


def test_the_fallback_answer_says_what_was_read_and_is_marked_partial():
    rails = r.Rails(r.Limits())
    assert "Nothing was found" in rails.fallback_answer("x")

    async def go():
        await rails.post_tool({"tool_name": r.TOOL_PREFIX + "route",
                               "tool_response": json.dumps({"scopes": [{"scope": "genesis", "ref": "Genesis 1:3"}]})},
                              "1", None)
        assert "Genesis 1:3" in rails.fallback_answer("x")
        await rails.post_tool({"tool_name": r.TOOL_PREFIX + "get_content", "agent_type": "sefaria-pageindex:reader",
                               "tool_response": [{"type": "text", "text": json.dumps(
                                   {"ref": "Genesis 1:1", "text": "In the beginning"})}]}, "2", None)

    asyncio.run(go())
    answer = rails.fallback_answer("the limit of $1 was reached")
    assert answer.startswith("Partial answer") and "limit of $1" in answer
    assert "Genesis 1:1: In the beginning" in answer
    assert rails.calls == [("lead", "route"), ("reader", "get_content")]


def test_the_child_environment_keeps_only_the_subscription_sign_in():
    env = sdk.child_env({"CLAUDE_CONFIG_DIR": "/seat", "ANTHROPIC_API_KEY": "k", "TAVILY_API_KEY": "k",
                         "DB_SECRET": "s", "GH_TOKEN": "t", "CLAUDE_CODE_SESSION_ID": "p", "CLAUDECODE": "1",
                         "PATH": "/bin"})
    assert env["CLAUDE_CONFIG_DIR"] == "/seat"
    for name in ("ANTHROPIC_API_KEY", "TAVILY_API_KEY", "DB_SECRET", "GH_TOKEN", "CLAUDE_CODE_SESSION_ID",
                 "CLAUDECODE"):
        assert env[name] == ""
    assert "PATH" not in env
    assert sdk.child_env({"CLAUDE_CODE_OAUTH_TOKEN": "o"})["CLAUDE_CODE_OAUTH_TOKEN"] == "o"
    with pytest.raises(sdk.SetupError):
        sdk.child_env({"ANTHROPIC_API_KEY": "k"})


def test_the_init_message_must_show_the_plugin_without_errors():
    good = {"plugins": [{"name": "sefaria-pageindex"}], "skills": ["sefaria-pageindex:search"]}
    assert sdk.verify_init(good) == {"skills": 1, "plugin_errors": 0}
    for bad in ({}, dict(good, skills=[]), dict(good, plugin_errors=[{"plugin": "inline[0]"}])):
        with pytest.raises(sdk.SetupError):
            sdk.verify_init(bad)
