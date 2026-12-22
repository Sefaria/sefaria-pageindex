"""The rails of one search, all in code: turn and dollar limits, the sub-agent cap, the idle timeout, one cost
ledger and the fallback answer. Nothing here calls a model."""
import json
import os
import time
from dataclasses import dataclass, field

PLUGIN = "sefaria-pageindex"
TOOL_PREFIX = f"mcp__plugin_{PLUGIN}_search__"
AGENT_TOOLS = ("Agent", "Task")
AGENT_TYPES = (f"{PLUGIN}:librarian", f"{PLUGIN}:reader")
MAX_TURNS = 250
DEFAULT_MAX_USD = 20.0
MAX_SUBAGENTS = 8
IDLE_SECONDS = 600.0
PASSAGE_HEAD = 200                       # characters of a read passage that a fallback answer shows


@dataclass(frozen=True)
class Limits:
    max_turns: int = MAX_TURNS
    max_usd: float = DEFAULT_MAX_USD
    max_subagents: int = MAX_SUBAGENTS
    idle_seconds: float = IDLE_SECONDS


def limits_from_env(env=None, **override) -> Limits:
    env = os.environ if env is None else env
    raw = (env.get("SPI_MAX_USD") or "").strip()
    try:
        max_usd = float(raw) if raw else DEFAULT_MAX_USD
    except ValueError:
        raise ValueError(f"SPI_MAX_USD must be a number, not {raw!r}") from None
    if max_usd <= 0:
        raise ValueError("SPI_MAX_USD must be above 0")
    return Limits(**dict({"max_usd": max_usd}, **{k: v for k, v in override.items() if v is not None}))


@dataclass
class Ledger:
    """The one cost ledger of a search: every model call of the search is added here, against one limit."""
    limit: float
    rows: list = field(default_factory=list)

    def add(self, source: str, usd) -> None:
        self.rows.append((source, float(usd or 0.0)))

    @property
    def total(self) -> float:
        return sum(usd for _, usd in self.rows)

    @property
    def remaining(self) -> float:
        return max(0.0, self.limit - self.total)


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_text(v) for v in value)
    if isinstance(value, dict):
        return _text(value.get("content") or value.get("text") or value.get("result") or "")
    return ""


class Rails:
    """The hooks of one search. They cap the sub-agents, note activity and remember what was found and read."""

    def __init__(self, limits: Limits, clock=time.monotonic):
        self.limits, self.clock = limits, clock
        self.last_activity = clock()
        self.active = {}                 # tool_use_id -> sub-agent type, while it runs
        self.peak = 0
        self.spawned = []                # sub-agent types, in the order they started
        self.denied = []
        self.calls = []                  # (agent type or "lead", tool name without the prefix)
        self.read = {}                   # ref -> first words of the passage get_content returned
        self.found = {}                  # scope -> the ref route or brief put forward

    def touch(self) -> None:
        self.last_activity = self.clock()

    def idle_for(self) -> float:
        return self.clock() - self.last_activity

    async def pre_tool(self, data, tool_use_id, context):
        self.touch()
        tool = data.get("tool_name", "")
        if tool not in AGENT_TOOLS:
            return {}
        kind = (data.get("tool_input") or {}).get("subagent_type", "")
        if data.get("agent_id"):
            return self._deny("A sub-agent cannot start another sub-agent.")
        if kind not in AGENT_TYPES:
            return self._deny(f"Only these sub-agents exist here: {', '.join(AGENT_TYPES)}.")
        if len(self.active) >= self.limits.max_subagents:
            return self._deny(f"{self.limits.max_subagents} sub-agents are already running. "
                              "Start this one after some of them return.")
        self.active[tool_use_id] = kind
        self.peak = max(self.peak, len(self.active))
        self.spawned.append(kind.split(":")[-1])
        return {}

    def _deny(self, reason: str) -> dict:
        self.denied.append(reason)
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}

    async def post_tool(self, data, tool_use_id, context):
        self.touch()
        tool = data.get("tool_name", "")
        if tool in AGENT_TOOLS:
            self.active.pop(tool_use_id, None)
        elif tool.startswith(TOOL_PREFIX):
            short = tool[len(TOOL_PREFIX):]
            self.calls.append((str(data.get("agent_type") or "lead").split(":")[-1], short))
            if data.get("hook_event_name") != "PostToolUseFailure":
                self._note(short, _text(data.get("tool_response")))
        return {}

    def _note(self, tool: str, text: str) -> None:
        try:
            answer = json.loads(text)
            if tool == "get_content" and answer.get("text"):
                self.read.setdefault(answer["ref"], " ".join(answer["text"].split())[:PASSAGE_HEAD])
            elif tool in ("route", "brief"):
                for card in answer.get("scopes", []):
                    if card.get("ref"):
                        self.found.setdefault(card["scope"], card["ref"])
        except (ValueError, AttributeError, KeyError, TypeError):
            pass

    def fallback_answer(self, reason: str) -> str:
        """What a search that did not finish can still say: the passages it read, word for word, or where it was
        going to look."""
        lines = [f"Partial answer: the search stopped before it finished ({reason})."]
        if self.read:
            lines += ["", "Passages that were read:"]
            lines += [f"- {ref}: {head}" for ref, head in list(self.read.items())[:20]]
        elif self.found:
            lines += ["", "Nothing was read yet. Places the search found and had not opened:"]
            lines += [f"- {ref}" for ref in list(self.found.values())[:10]]
        else:
            lines += ["", "Nothing was found or read."]
        return "\n".join(lines)
