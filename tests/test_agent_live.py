"""spi ask end to end. exact_ref, librarian_reader_split, budget_stop and turn_stop call Claude on the
subscription of ~/.config/sefaria-pageindex/claude.env, with Haiku as lead. idle_timeout, concurrency_cap and
fallback_answer give the real runner a stubbed stream, so its rail code runs without a model."""
import asyncio
import json

from claude_agent_sdk import ResultMessage, SystemMessage

from runner import rails as r
from runner import sdk

ENV = {"CLAUDE_CONFIG_DIR": "/nowhere"}                  # stubbed runs: no model is called
PREFIX = r.TOOL_PREFIX


def ask(question, tmp_path, **limits):
    return asyncio.run(sdk.run(question, r.limits_from_env({"SPI_MAX_USD": "1.5"}, **limits), "haiku",
                               trace_dir=tmp_path))


def test_exact_ref(tmp_path):
    out = ask("Quote the Hebrew of Genesis 1:1 exactly.", tmp_path)
    assert not out.partial, out.reason
    assert "Genesis 1:1" in [s["ref"] for s in out.sources], out.answer
    assert out.sources[0]["url"].startswith("https://www.sefaria.org/")
    assert 0 < out.cost <= 1.5 and out.turns >= 1
    assert any(name == "get_content" for _, name in out.calls)
    assert list(tmp_path.glob("*.jsonl")), "the plugin's trace hook wrote nothing"


def test_librarian_reader_split(tmp_path):
    out = ask("Where does the Talmud discuss saving a life on Shabbat, and what sources does it give?", tmp_path)
    assert not out.partial, out.reason
    assert {"librarian", "reader"} <= set(out.agents), out.agents
    browsed = {name for who, name in out.calls if who == "librarian"}
    assert browsed and "get_content" not in browsed
    assert "get_content" in {name for who, name in out.calls if who == "reader"}
    assert out.sources


def test_budget_stop(tmp_path):
    out = asyncio.run(sdk.run("Who was Hillel?", r.Limits(max_usd=0.0001), "haiku", trace_dir=tmp_path))
    assert out.partial and "limit of $0.0001" in out.reason, out.reason
    assert out.answer.startswith("Partial answer")


def test_turn_stop(tmp_path):
    out = ask("Who was Hillel?", tmp_path, max_turns=1)
    assert out.partial and "limit of 1 turns" in out.reason, out.reason
    assert out.answer.startswith("Partial answer")


class Stub:
    """A client whose stream is scripted; the hooks it calls are the ones the runner put in the options."""

    def __init__(self, options, script):
        self.options, self.script, self.interrupted = options, script, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get_mcp_status(self):
        return {"mcpServers": [{"name": sdk.SERVER, "status": "connected"}]}

    async def query(self, prompt):
        self.prompt = prompt

    async def interrupt(self):
        self.interrupted = True

    async def hook(self, event, data, call="c"):
        return await self.options.hooks[event][0].hooks[0](data, call, None)

    async def receive_response(self):
        yield SystemMessage(subtype="init", data={"plugins": [{"name": r.PLUGIN}], "skills": [sdk.SKILL]})
        async for message in self.script(self):
            yield message


def stubbed(script, tmp_path, limits=None, **extra):
    made = []

    def factory(options):
        made.append(Stub(options, script))
        return made[0]

    extra.setdefault("get_text", lambda ref: "In the beginning God created")
    out = asyncio.run(sdk.run("q", limits or r.Limits(), trace_dir=tmp_path, client_factory=factory, env=ENV, **extra))
    return out, made[0]


def result(subtype="success", text="ok", cost=0.01):
    return ResultMessage(subtype=subtype, duration_ms=1, duration_api_ms=1, is_error=subtype != "success",
                         num_turns=3, session_id="s", total_cost_usd=cost, result=text)


async def read_genesis(client):
    await client.hook("PostToolUse", {"tool_name": PREFIX + "get_content", "hook_event_name": "PostToolUse",
                                      "tool_response": json.dumps({"ref": "Genesis 1:1", "text": "In the beginning"})})


def test_idle_timeout(tmp_path):
    async def silent(client):
        await read_genesis(client)
        await asyncio.sleep(30)
        yield result()

    out, client = stubbed(silent, tmp_path, r.Limits(idle_seconds=0.3))
    assert out.partial and "nothing happened for 0.3 s" in out.reason
    assert client.interrupted and out.seconds < 10 and "Genesis 1:1" in out.answer


def test_idle_timeout_is_not_reached_while_hooks_run(tmp_path):
    async def busy(client):
        for _ in range(6):
            await asyncio.sleep(0.1)
            await read_genesis(client)
        yield result()

    out, client = stubbed(busy, tmp_path, r.Limits(idle_seconds=0.35))
    assert not out.partial and not client.interrupted and out.answer == "ok"


def test_concurrency_cap(tmp_path):
    answers = []

    async def many(client):
        call = {"tool_name": "Agent", "tool_input": {"subagent_type": "sefaria-pageindex:reader"}}
        for i in range(12):
            answers.append(await client.hook("PreToolUse", call, f"t{i}"))
        yield result()

    out, client = stubbed(many, tmp_path)
    assert sum("hookSpecificOutput" in a for a in answers) == 4 and len(out.agents) == 8
    assert client.options.max_turns == 250 and client.options.max_budget_usd == 20
    assert client.options.setting_sources == [] and client.prompt == f"/{sdk.SKILL} q"


def test_fallback_answer(tmp_path):
    async def cut_off(client):
        await read_genesis(client)
        yield result("error_max_budget_usd", None, 0.5)

    out, _ = stubbed(cut_off, tmp_path, r.Limits(max_usd=0.4))
    assert out.partial and out.cost == 0.5 and out.turns == 3
    assert out.answer.startswith("Partial answer") and "Genesis 1:1: In the beginning" in out.answer

    async def broken(client):
        await read_genesis(client)
        raise RuntimeError("the process ended")
        yield

    out, _ = stubbed(broken, tmp_path)
    assert out.partial and "the process ended" in out.reason and "Genesis 1:1" in out.answer


def test_fallback_answer_when_nothing_was_written(tmp_path):
    async def empty(client):
        yield result(text="")

    out, _ = stubbed(empty, tmp_path)
    assert out.partial and out.reason == "no answer was written"


def test_fallback_answer_is_not_used_when_quotes_are_fixed_by_the_reread(tmp_path):
    async def quoting(client):
        yield result(text='x\n```citations\n[{"ref":"Genesis 1:1","quote":"God made"}]\n```', cost=0.2)

    async def reread(prompt):
        return '[{"i":0,"quote":"God created"}]'

    out, _ = stubbed(quoting, tmp_path, reread=reread)
    assert not out.partial and out.reread == 1 and not out.dropped and out.cost == 0.2
