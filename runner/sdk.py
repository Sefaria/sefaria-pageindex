"""One search through the Claude Agent SDK: the plugin, its rails, the cost ledger and the quote check."""
import asyncio
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, HookMatcher, ResultMessage,
                              SystemMessage, TextBlock)

from jobs.common import load_claude_env
from runner import quotes
from runner.rails import PLUGIN, TOOL_PREFIX, Ledger, Limits, Rails, limits_from_env
from spi.paths import BUILD_DIR, REPO

PLUGIN_DIR = REPO / "agent" / "plugin"
SKILL = f"{PLUGIN}:search"
SERVER = f"plugin:{PLUGIN}:search"
LEAD_MODEL = "claude-sonnet-5-5"
REREAD_MODEL = "sonnet"
AUTH_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR")
SECRET_ENDINGS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


class SetupError(RuntimeError):
    """The search cannot start: no subscription sign-in, or the plugin did not load."""


def child_env(env: dict = None) -> dict:
    """The environment of the Claude process: the subscription sign-in from claude.env, every other secret and the
    parent session's own variables blanked (the SDK lays these over the process environment)."""
    env = load_claude_env() if env is None else env
    if not any(env.get(v) for v in AUTH_VARS):
        raise SetupError("no Claude subscription sign-in: put CLAUDE_CODE_OAUTH_TOKEN or CLAUDE_CONFIG_DIR in "
                         "~/.config/sefaria-pageindex/claude.env")
    out = {}
    for name, value in env.items():
        session = name.startswith("CLAUDE_CODE_") or name in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT")
        if name in AUTH_VARS:
            out[name] = value
        elif session or name.upper().endswith(SECRET_ENDINGS):
            out[name] = ""
    out.update(
        CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
        CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1",     # a sub-agent call returns its report, so the cap can count
        ENABLE_CLAUDEAI_MCP_SERVERS="false",
        ENABLE_TOOL_SEARCH="false",
        MCP_TIMEOUT="120000",
    )
    return out


def build_options(rails: Rails, model: str, cwd: str, env: dict) -> ClaudeAgentOptions:
    post = [HookMatcher(hooks=[rails.post_tool])]
    return ClaudeAgentOptions(
        plugins=[{"type": "local", "path": str(PLUGIN_DIR)}],
        setting_sources=[],
        strict_mcp_config=False,
        model=model,
        max_turns=rails.limits.max_turns,
        max_budget_usd=rails.limits.max_usd,
        tools=["Agent", "Skill"],
        allowed_tools=["Agent", "Skill", f"{TOOL_PREFIX}*"],
        permission_mode="dontAsk",
        hooks={"PreToolUse": [HookMatcher(hooks=[rails.pre_tool])], "PostToolUse": post, "PostToolUseFailure": post},
        cwd=cwd,
        env=env,
    )


def verify_init(data: dict) -> dict:
    """The init message must list the plugin and its search skill with no plugin_errors: the SDK skips a bad path
    silently."""
    plugins = [p.get("name") for p in data.get("plugins") or []]
    skills = [s for s in data.get("skills") or [] if s.startswith(f"{PLUGIN}:")]
    errors = data.get("plugin_errors") or []
    if PLUGIN not in plugins or SKILL not in skills or errors:
        raise SetupError(f"the plugin did not load: plugins {plugins}, skills {skills}, plugin_errors {errors}")
    return {"skills": len(skills), "plugin_errors": len(errors)}


async def wait_for_server(client, seconds: float = 120) -> None:
    deadline = time.monotonic() + seconds
    while True:
        servers = (await client.get_mcp_status()).get("mcpServers", [])
        status = next((s.get("status") for s in servers if s.get("name") == SERVER), "absent")
        if status == "connected":
            return
        if status == "failed" or time.monotonic() > deadline:
            raise SetupError(f"the search server is {status}")
        await asyncio.sleep(0.3)


async def check_init(client_factory=ClaudeSDKClient, env: dict = None) -> dict:
    """Load the plugin and read the init message; a local slash command, so no model is called."""
    rails = Rails(limits_from_env())
    with tempfile.TemporaryDirectory(prefix="spi-ask-") as cwd:
        options = build_options(rails, LEAD_MODEL, cwd, child_env(env))
        async with client_factory(options=options) as client:
            await wait_for_server(client)
            await client.query("/cost")
            async for message in client.receive_response():
                if isinstance(message, SystemMessage) and message.subtype == "init":
                    return verify_init(message.data)
    raise SetupError("no init message")


def passage_reader():
    """get_text(ref) -> everything get_content returns for it, all parts. The service loads on first use."""
    from search.registry import BadRequest, Service
    service = []

    def get_text(ref: str) -> str:
        if not service:
            service.append(Service())
        try:
            answer = service[0].call("get_content", {"ref": ref})
            texts = [answer.get("text", "")]
            for part in range(2, int(answer.get("parts", 1)) + 1):
                texts.append(service[0].call("get_content", {"ref": ref, "part": part}).get("text", ""))
        except BadRequest:
            return ""
        return "\n".join(texts)

    return get_text


def sonnet_reread(ledger: Ledger, env: dict, cwd: str, idle_seconds: float):
    """One call to Sonnet with no tools, its cost in the search's ledger and under what is left of its limit."""
    from claude_agent_sdk import query

    async def ask(prompt: str) -> str:
        options = ClaudeAgentOptions(model=REREAD_MODEL, tools=[], setting_sources=[], strict_mcp_config=True,
                                     max_turns=1, max_budget_usd=ledger.remaining, permission_mode="dontAsk",
                                     cwd=cwd, env=env)
        answer, cost = "", 0.0

        async def run():
            nonlocal answer, cost
            async for message in query(prompt=prompt, options=options):
                if isinstance(message, ResultMessage):
                    answer, cost = message.result or "", message.total_cost_usd

        try:
            await asyncio.wait_for(run(), idle_seconds)
        except Exception:                                   # no re-read: the failed quotes are dropped
            pass
        ledger.add("quote_reread", cost)
        return answer

    return ask


@dataclass
class Result:
    question: str
    answer: str = ""
    sources: list = field(default_factory=list)
    dropped: list = field(default_factory=list)
    reread: int = 0
    partial: bool = False
    reason: str = ""
    cost: float = 0.0
    ledger: list = field(default_factory=list)
    turns: int = 0
    seconds: float = 0.0
    agents: list = field(default_factory=list)
    calls: list = field(default_factory=list)          # (who, search tool), sub-agents included
    trace_dir: str = ""


async def _collect(client, rails: Rails) -> tuple:
    """(ResultMessage or None, why it stopped). Every message and every hook call counts as activity."""
    stream = client.receive_response().__aiter__()
    step = None
    try:
        while True:
            step = step or asyncio.ensure_future(stream.__anext__())
            left = rails.limits.idle_seconds - rails.idle_for()
            if left <= 0:
                try:
                    await asyncio.wait_for(client.interrupt(), 10)
                except Exception:
                    pass
                return None, f"nothing happened for {rails.limits.idle_seconds:g} s"
            done, _ = await asyncio.wait({step}, timeout=left)
            if not done:
                continue                                   # a hook may have run meanwhile: look again
            try:
                message = step.result()
            except StopAsyncIteration:
                return None, "the session ended without a result"
            step = None
            rails.touch()
            if isinstance(message, SystemMessage) and message.subtype == "init":
                verify_init(message.data)
            elif isinstance(message, ResultMessage):
                return message, ""
    finally:
        if step is not None and not step.done():
            step.cancel()


def _stopped(result, limits: Limits) -> str:
    """Why a ResultMessage is not a finished answer, or "" when it is one."""
    if result.subtype == "error_max_budget_usd":
        return f"the limit of ${limits.max_usd:g} was reached"
    if result.subtype == "error_max_turns":
        return f"the limit of {limits.max_turns} turns was reached"
    if result.subtype != "success" or result.is_error:
        return f"{result.subtype}: {(result.result or '; '.join(result.errors or []))[:200]}"
    if not (result.result or "").strip():
        return "no answer was written"
    return ""


async def run(question: str, limits: Limits = None, model: str = None, trace_dir=None,
              client_factory=ClaudeSDKClient, get_text=None, reread=None, env: dict = None) -> Result:
    limits = limits or limits_from_env()
    rails, ledger, started = Rails(limits), Ledger(limits.max_usd), time.monotonic()
    trace_dir = Path(trace_dir or BUILD_DIR / "runs" / time.strftime("%Y%m%d-%H%M%S")).resolve()
    out = Result(question, trace_dir=str(trace_dir))
    env = dict(child_env(env), SPI_TRACE_DIR=str(trace_dir), SPI_ASK="1")
    with tempfile.TemporaryDirectory(prefix="spi-ask-") as cwd:
        result, reason = None, ""
        try:
            async with client_factory(options=build_options(rails, model or LEAD_MODEL, cwd, env)) as client:
                await wait_for_server(client)
                await client.query(f"/{SKILL} {question}")
                rails.touch()
                result, reason = await _collect(client, rails)
        except SetupError:
            raise
        except Exception as error:                          # the search still answers with what it has
            reason = reason or f"{type(error).__name__}: {str(error)[:200]}"
        if result is not None:
            ledger.add("search", result.total_cost_usd)
            out.turns = result.num_turns
            reason = _stopped(result, limits)
        if reason:
            out.partial, out.reason = True, reason
            out.answer = rails.fallback_answer(reason)
        else:
            if reread is None and ledger.remaining > 0:
                reread = sonnet_reread(ledger, env, cwd, limits.idle_seconds)
            checked = await quotes.check(result.result, get_text or passage_reader(), reread, list(rails.read))
            out.answer, out.sources = checked.answer, checked.citations
            out.dropped, out.reread = checked.dropped, checked.reread
    out.cost, out.ledger = ledger.total, ledger.rows
    out.seconds, out.agents, out.calls = time.monotonic() - started, rails.spawned, rails.calls
    return out
