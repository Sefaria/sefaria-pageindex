"""Summary job driver: packs waiting rows into engine calls (agy, cursor, haiku, sonnet, fake), splits each reply back
into the per-shard outputs, gates row by row, retries only failed rows, waits out quotas, writes the ledger."""
from __future__ import annotations

import argparse
import collections
import fcntl
import hashlib
import heapq
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from jobs import gates, gates_he, shards
from spi.paths import BUILD_DIR
from jobs.common import (CONFIG, FALLBACK_CEILING, PROMPT_HE_PATH, PROMPT_PATH, SCHEMA_PATH, Scope, append_jsonl, count_tokens,
                         ledger_path, load_claude_env, now_iso, selection, shards_root)

WORK_DIR = Path(os.environ.get("JOBS_WORK_DIR") or BUILD_DIR / "jobs-work")
SONNET_MODEL = "claude-sonnet-5-5"
HAIKU_MODEL = "claude-haiku-5-5"
EXIT_FAILED_ROWS, EXIT_CONFIG, EXIT_LOCKED = 3, 12, 13
CHEAP = ("agy", "cursor", "haiku")
LANGS = ("en", "he")
FIT_MISSES = 40          # rows that may not fit before a call is closed
BREAKER_ERRORS = 3       # call errors in a row before an engine is rested
SCOPE_CACHE = 16
QUOTA_RE = re.compile(r"quota|rate[ -]?limit|usage limit|too many requests|\b429\b|exhausted|out of (?:credits|usage)"
                      r"|resource_exhausted|limit (?:reached|exceeded)", re.I)
BAD_MODEL_RE = re.compile(r"invalid model selection|\bmodel\b[^\n]{0,120}\bnot recogni[sz]ed", re.I)
PICKS = ("agy", "cursor")          # engines whose model is named in JOBS_<ENGINE>_MODEL


class BadModel(Exception):
    """An engine rejected the configured model: a config error, so the run stops (never a Sonnet fallback)."""


# ------------------------------------------------------------------ engine pool (quota-aware rotation)
_RESET_RE = re.compile(r"resets? in\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?", re.I)


def reset_seconds(detail: str, default: float = 3600.0) -> float:
    """Seconds until a quota resets, read from messages like "Resets in 52m39s"; default one hour; plus a minute."""
    m = _RESET_RE.search(detail or "")
    if m and any(m.groups()):
        h, mi, se = (int(x or 0) for x in m.groups())
        return h * 3600 + mi * 60 + se + float(os.environ.get("JOBS_QUOTA_MARGIN_S", "60"))
    return default


def pool_engines(engine_flag: str | None) -> list[str]:
    """The engines the workers rotate over: JOBS_ENGINES (default agy,cursor; haiku is opt-in because it shares the
    Claude subscription with interactive sessions). --engine agy|cursor puts that engine first."""
    names = [e.strip() for e in os.environ.get("JOBS_ENGINES", "agy,cursor").split(",") if e.strip()]
    bad = [e for e in names if e not in ("agy", "cursor", "haiku")]
    if bad or not names:
        raise SystemExit(f"JOBS_ENGINES must list agy, cursor and/or haiku; got {names}")
    if engine_flag in names:
        names = [engine_flag] + [e for e in names if e != engine_flag]
    return names


class EnginePool:
    """Round-robin over engines; an engine that reports a quota is parked until its reset. A quota never ends the
    run: when nothing can be dispatched the caller sleeps until the next reset."""

    def __init__(self, names: list[str]):
        self.names = list(names)
        self.blocked: dict[str, float] = {}
        self.rr = 0

    def block(self, name: str, seconds: float) -> None:
        self.blocked[name] = max(self.blocked.get(name, 0.0), time.time() + seconds)

    def parked_for(self, name: str) -> float:
        return max(0.0, self.blocked.get(name, 0.0) - time.time())

    def free(self) -> list[str]:
        """The engines not parked, in round-robin order; call used() for the one that gets the work."""
        k = self.rr % len(self.names)
        return [n for n in self.names[k:] + self.names[:k] if not self.parked_for(n)]

    def used(self, name: str) -> None:
        if name in self.names:
            self.rr = self.names.index(name) + 1

    def next_reset(self) -> float:
        """Seconds to the nearest reset among parked engines (sonnet included); 0 when none is parked."""
        return min((w for w in (self.parked_for(n) for n in self.blocked) if w > 0), default=0.0)


# ------------------------------------------------------------------ models
def engine_model(eng: str) -> str:
    """The model of an engine, from JOBS_AGY_MODEL or JOBS_CURSOR_MODEL. "-fast" variants are refused."""
    var = f"JOBS_{eng.upper()}_MODEL"
    model = os.environ.get(var, "")
    if not model:
        raise SystemExit(f"set {var} to the model the {eng} engine should use")
    if model.endswith("-fast"):
        raise SystemExit(f"{var} is a -fast model: {model}; refusing")
    return model


# ------------------------------------------------------------------ prompt and output parsing
ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"      # no i, l, o, 0, 1


def call_ids(keys: list[tuple[str, str]]) -> list[str]:
    """One 3-character id per row of a call, hashed from the row's (work, ref) and the call's row set. They carry no
    order, so a model that skips a row and renumbers the rest writes ids that were never sent."""
    seed = json.dumps(sorted(keys), ensure_ascii=False)
    for salt in itertools.count():
        ids: list[str] = []
        for key in keys:
            for n in itertools.count():
                h = int.from_bytes(hashlib.sha256(f"{seed}|{salt}|{n}|{key}".encode()).digest()[:8], "big")
                code = "".join(ID_ALPHABET[h // len(ID_ALPHABET) ** i % len(ID_ALPHABET)] for i in range(3))
                if code not in ids and not code.isdigit():
                    break
            ids.append(code)
        if len(ids) < 3 or ids not in (sorted(ids), sorted(ids, reverse=True)):
            return ids


def prompt_row(row_id: str, row: dict, work: str | None = None) -> dict:
    """A row as the model sees it: a short id to echo back (models garble refs) and the node's ref as context only.
    The refs of the parts are left out: a model that sees them quotes them, and the gate rejects the row."""
    d = {"ref": str(row_id)}
    if work:
        d["work"] = work
    d["node"] = row["ref"]
    if "title" in row:
        d["title"] = row["title"]
    for k in ("children", "notes"):
        if k in row:
            d[k] = [{f: v for f, v in part.items() if f not in ("ref", "truncated")} | (
                {"truncated": True} if part.get("truncated") else {}) for part in row[k]]
    return d


def _compact(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def build_prompt(inp: dict) -> str:
    given = inp["rows"]
    ids = [r.get("id") for r in given]
    if None in ids:
        ids = call_ids([(r.get("work") or "", r["ref"]) for r in given])
    rows = [prompt_row(i, r, r.get("work")) for i, r in zip(ids, given)]
    path = PROMPT_HE_PATH if given and given[0].get("lang") == "he" else PROMPT_PATH     # one language per call
    return path.read_text(encoding="utf-8").rstrip() + "\n\nINPUT:\n" + _compact({"rows": rows}) + "\n"


def extract_json(text: str):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except ValueError:
            return None
    return None


def parse_engine_output(stdout: str):
    """(obj or None, error_text). Handles agy's structured_output, a claude/cursor `result` string, or bare JSON."""
    try:
        d = json.loads(stdout)
    except ValueError:
        lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("{")]
        d = None
        for ln in reversed(lines):
            try:
                d = json.loads(ln)
                break
            except ValueError:
                continue
        if d is None:
            return extract_json(stdout), "output is not JSON"
    if not isinstance(d, dict):
        return None, "output is not an object"
    if isinstance(d.get("structured_output"), dict):
        return d["structured_output"], ""
    if "rows" in d:
        return d, ""
    failed = d.get("is_error") or (d.get("status") not in (None, "SUCCESS", "success"))
    for key in ("result", "response", "text"):
        if isinstance(d.get(key), str):
            obj = extract_json(d[key])
            if obj is not None:
                return obj, ""
            return None, ("engine error: " if failed else "no JSON in reply: ") + d[key][:300]
    return None, json.dumps(d)[:300]



# ------------------------------------------------------------------ host cool-down gate
def _cpu_temp_c() -> float | None:
    """Hottest coretemp sensor (package or core) in degrees C, or None when unreadable."""
    best = None
    for hw in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (hw / "name").read_text().strip() != "coretemp":
                continue
            for t in hw.glob("temp*_input"):
                v = int(t.read_text()) / 1000
                best = v if best is None else max(best, v)
        except (OSError, ValueError):
            continue
    return best


def _mem_available_gb() -> float | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


_cool_lock = threading.Lock()


def wait_until_cool(stop: threading.Event, label: str) -> None:
    """Hold a new engine call until the CPU is under JOBS_MAX_CPU_C (default 85) and MemAvailable is over
    JOBS_MIN_MEM_GB (default 1.5). Calls already running are never interrupted. JOBS_MAX_CPU_C=0 turns it off."""
    max_c = float(os.environ.get("JOBS_MAX_CPU_C", "85"))
    min_gb = float(os.environ.get("JOBS_MIN_MEM_GB", "1.5"))
    if max_c <= 0:
        return
    said = False
    while not stop.is_set():
        with _cool_lock:
            temp, mem = _cpu_temp_c(), _mem_available_gb()
            hot = temp is not None and temp >= max_c
            low = mem is not None and mem < min_gb
            if not hot and not low:
                return
        if not said:
            print(f"{label}: waiting to cool (cpu {temp}C, limit {max_c}C; mem {mem and round(mem, 1)} GB, min {min_gb})",
                  flush=True)
            said = True
        time.sleep(float(os.environ.get("JOBS_COOL_POLL_S", "20")))

# ------------------------------------------------------------------ engines
def _run(cmd, stdin_text, env=None, timeout=1800):
    t0 = time.time()
    try:
        p = subprocess.run(cmd, input=stdin_text, capture_output=True, text=True, timeout=timeout,
                           cwd=str(WORK_DIR), env=env)
        return p.returncode, p.stdout, p.stderr, time.time() - t0
    except subprocess.TimeoutExpired:
        return 124, "", "timeout", time.time() - t0
    except OSError as e:
        return 127, "", str(e), time.time() - t0


INPUT_MARK = "\n\nINPUT:\n"
# A bare `claude -p` loads the whole Claude Code harness on every call: user hooks, plugins, MCP servers, the tool
# list and CLAUDE.md, about 45-55k extra context tokens plus side calls. Measured 2026-11-29 on two real shards
# (Haiku 5.5): reported cost per call fell about 9x with these flags, rows and word counts unchanged. --effort low
# trims Haiku's adaptive thinking about 20%; thinking cannot be switched off (MAX_THINKING_TOKENS=0 and
# alwaysThinkingEnabled=false had no effect).
CLAUDE_LEAN = ["--setting-sources", "", "--strict-mcp-config", "--tools", "", "--no-session-persistence",
               "--exclude-dynamic-system-prompt-sections", "--effort", "low"]


def claude_command(model: str, prompt: str) -> tuple[list[str], str]:
    """(argv, stdin) for a lean claude call: the task instructions become the system prompt, the INPUT goes on stdin."""
    head, mark, tail = prompt.partition(INPUT_MARK)
    base = ["claude", "-p", "--model", model, "--output-format", "json"] + CLAUDE_LEAN
    if not mark:
        return base, prompt
    return base + ["--system-prompt", head], "INPUT:\n" + tail


class ClaudeBudget:
    """Daily cap on Claude calls (haiku and sonnet share the Claude subscription with interactive sessions).
    JOBS_CLAUDE_DAILY_CAP (default 1000; 0 = no Claude calls) counts today's ledger rows, local time, across resumes.
    Known slack: a row is written when a call ends, so calls in flight when the runner is killed are not counted
    after the restart (at most PARALLEL per restart; the watchdog restarts at most 6 times a day), and calls in
    flight at midnight may be counted on either day (at most PARALLEL). The cap guards the subscription, not an exact
    count, so this slack is accepted."""

    def __init__(self):
        self.lock = threading.Lock()
        self.day = None
        self.used = 0

    @staticmethod
    def _load(day: str) -> int:
        n = 0
        p = ledger_path()
        if p.exists():
            with open(p, encoding="utf-8") as f:
                for line in f:
                    if day not in line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("engine") in ("haiku", "sonnet") and str(r.get("at", "")).startswith(day):
                        n += 1
        return n

    def take(self) -> bool:
        """True (and one call counted) while today is under the cap; False once it is reached."""
        cap = int(os.environ.get("JOBS_CLAUDE_DAILY_CAP", "1000"))
        with self.lock:
            day = time.strftime("%Y-%m-%d")
            if day != self.day:
                self.day, self.used = day, self._load(day)
            if self.used >= cap:
                return False
            self.used += 1
            return True


def seconds_to_midnight() -> float:
    t = time.localtime()
    return 86400 - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec) + 60



def call_real(engine: str, model: str, prompt: str):
    """(status, obj, detail, seconds); status is ok, bad_json, engine_error, config_error or quota."""
    if engine == "agy":
        if len(prompt.encode("utf-8")) > 125_000:
            return "engine_error", None, "prompt too large for one argument", 0.0
        cmd = ["agy", "--model", model, "--output-format", "json", "--json-schema", str(SCHEMA_PATH), "-p=" + prompt]
        rc, out, err, secs = _run(cmd, None)
    elif engine == "cursor":
        extra = shlex.split(os.environ.get("JOBS_CURSOR_ARGS", ""))
        # prompt on stdin: a single argv string over 128 KB fails with E2BIG ("Argument list too long")
        cmd = ["cursor-agent", "-p", "--output-format", "json", "--mode", "ask", "--model", model] + extra
        rc, out, err, secs = _run(cmd, prompt)
    elif engine in ("sonnet", "haiku"):
        cmd, stdin = claude_command(SONNET_MODEL if engine == "sonnet" else HAIKU_MODEL, prompt)
        rc, out, err, secs = _run(cmd, stdin, env=load_claude_env())
    else:
        raise ValueError(engine)
    obj, why = parse_engine_output(out) if out.strip() else (None, "empty output")
    if obj is None or rc != 0:
        blob = f"{err}\n{out}"[:4000]
        # failed calls only; a parsed reply is model text, so then only stderr counts
        if rc != 0 and BAD_MODEL_RE.search(blob if obj is None else err):
            return "config_error", None, (err.strip() or out.strip())[:500], secs
        if QUOTA_RE.search(blob):
            return "quota", None, blob.strip()[:500], secs
        return ("bad_json" if rc == 0 else "engine_error"), obj, (err.strip() or why)[:500], secs
    return "ok", obj, "", secs


_FAKE_QUOTA_SEEN: set = set()     # JOBS_FAKE_QUOTA_ONCE: each engine reports a quota only on its first call


def call_fake(engine: str, rows: list[dict]):
    """Deterministic, model-free. `rows` carry id, shard, stage and children.
    JOBS_FAKE_MODE: quota | fallback (engines fail, sonnet ok) | other_ok (a row's first try fails) | fail.
    JOBS_FAKE_BAD_SHARDS (comma list of shard numbers) limits the failing modes to the rows of those shards."""
    mode = os.environ.get("JOBS_FAKE_MODE", "")
    bad_shards = {x for x in os.environ.get("JOBS_FAKE_BAD_SHARDS", "").split(",") if x}
    hit = [bool(mode) and (not bad_shards or str(r["shard"]) in bad_shards) for r in rows]
    quota_engines = {x for x in os.environ.get("JOBS_FAKE_QUOTA_ENGINES", "").split(",") if x}
    if any(hit) and mode == "quota" and (not quota_engines or engine in quota_engines):
        once = os.environ.get("JOBS_FAKE_QUOTA_ONCE") == "1"
        if not once or engine not in _FAKE_QUOTA_SEEN:
            _FAKE_QUOTA_SEEN.add(engine)
            return "quota", None, "fake: rate limit reached. Resets in 0m1s", 0.0
    out = []
    for r, h in zip(rows, hit):
        bad = h and ((mode == "fallback" and engine != "sonnet") or (mode == "other_ok" and r["stage"] == 0)
                     or mode == "fail")
        good = "תקציר לדוגמה." if r.get("lang") == "he" else f"Fake summary of {len(r['children'])} parts."
        out.append({"ref": str(r["id"]), "summary": "I cannot summarise this." if bad else good})
    return "ok", {"rows": out}, "", 0.0


def call_engine(engine: str, model: str, rows: list[dict], fake: bool, budget: ClaudeBudget, stop: threading.Event):
    """The worker's job: cooling gate, Claude budget (reserved right before dispatch, so it never crosses midnight),
    then the call. status "denied" means the daily Claude cap is used up and nothing was called."""
    if not fake:
        wait_until_cool(stop, f"{engine} {len(rows)} rows")
    if engine in ("haiku", "sonnet") and not budget.take():
        return "denied", None, "", 0.0
    if fake:
        return call_fake(engine, rows)
    return call_real(engine, model, build_prompt({"rows": rows}))


# ------------------------------------------------------------------ state
class RunState:
    def __init__(self, scopes_dir=None):
        self.stop = threading.Event()
        self.attempted = 0        # shards sent this run that the ledger had not seen
        self.fallbacks = 0        # shard-sends to Sonnet this run
        # A bounded LRU: a full-library pass touches all 12,576 scopes, and keeping every tree, sidecar and
        # markdown in memory reached 5 GB (earlyoom killed the run). Rows are grouped by scope, so 16 is plenty.
        self.scopes: collections.OrderedDict[str, Scope] = collections.OrderedDict()
        self.scopes_dir = scopes_dir
        self.seen = ledger_shards()
        self.prior_attempted, self.prior_fallbacks = prior_ledger_counts()

    def scope(self, slug):
        if slug in self.scopes:
            self.scopes.move_to_end(slug)
        else:
            self.scopes[slug] = Scope(slug, self.scopes_dir)
            while len(self.scopes) > SCOPE_CACHE:
                self.scopes.popitem(last=False)
        return self.scopes[slug]


def ledger_rows():
    """Summary-call rows of the ledger (the gate's judge calls, kind "judge", are not shard work)."""
    try:
        with open(ledger_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("kind") != "judge":
                    yield r
    except OSError:
        return


def members_of(row: dict) -> list[tuple]:
    """(scope, shard) pairs a ledger row carried; older rows are one shard per call."""
    if row.get("members"):
        return [(m[0], m[1]) for m in row["members"]]
    return [(row.get("scope"), row.get("shard"))]


def ledger_shards() -> set:
    return {k for r in ledger_rows() for k in members_of(r)}


def prior_ledger_counts() -> tuple[int, int]:
    """(distinct shards attempted, shard-sends to Sonnet) already in the ledger, so the ceiling spans resumes."""
    shards_seen, sonnet = set(), 0
    for r in ledger_rows():
        m = members_of(r)
        shards_seen.update(m)
        if r.get("engine") == "sonnet" and r.get("status") != "quota" and not r.get("split"):
            sonnet += len(m)
    return len(shards_seen), sonnet


def fallback_room(state: RunState) -> int:
    """How many more shard-sends to Sonnet stay within the ceiling: 2% of all shards attempted (this run plus the
    ledger), with a small-sample floor of JOBS_FALLBACK_FLOOR (default 3)."""
    floor = int(os.environ.get("JOBS_FALLBACK_FLOOR", "3"))
    total = state.prior_attempted + state.attempted
    used = state.prior_fallbacks + state.fallbacks
    return max(0, int(max(floor, FALLBACK_CEILING * total) - used))


def fallback_allowed(state: RunState) -> bool:
    return fallback_room(state) >= 1


# ------------------------------------------------------------------ order
def categories() -> dict:
    """{work slug: (category of two levels, core)} from config/works.resolved.json."""
    from corpus import gen
    p = CONFIG / "works.resolved.json"
    if not p.exists():
        return {}
    works = json.loads(p.read_text(encoding="utf-8"))["works"]
    return {gen.work_slug(w["title"], CONFIG): ("/".join(w["categories"][:2]), bool(w.get("core"))) for w in works}


def priority_bands(path: Path | None = None) -> tuple[dict, int]:
    """({work slug: band, 0 first}, number of bands) from config/summary-priority.json. A title that is not a work in
    works.resolved.json stops the run: a misspelt one would silently lose its place."""
    from corpus import gen
    bands = json.loads((path or CONFIG / "summary-priority.json").read_text(encoding="utf-8"))["bands"]
    works = json.loads((CONFIG / "works.resolved.json").read_text(encoding="utf-8"))["works"]
    known = {w["title"] for w in works}
    unknown = [t for b in bands for t in b["titles"] if t not in known]
    if unknown:
        raise SystemExit(f"summary-priority.json: not a work title: {unknown[:5]}")
    return {gen.work_slug(t, CONFIG): i for i, b in enumerate(bands) for t in b["titles"]}, len(bands)


def row_tier(level: int, tok_est: int, noteed: bool) -> int:
    """0: every upper-level node, and a node of 800 tokens or more without its own note. 1: small or noteed."""
    return 0 if level >= 2 or (tok_est >= 800 and not noteed) else 1


class Item:
    __slots__ = ("slug", "shard", "ref", "tier", "pos", "tried", "avoid", "errors", "strict", "why", "size", "lang")

    def __init__(self, slug, shard, ref, tier, pos, st):
        self.slug, self.shard, self.ref, self.tier, self.pos = slug, shard, ref, tier, pos
        self.tried = list(st.get("tried", []))
        self.avoid = list(st.get("avoid", []))
        self.errors = st.get("errors", 0)
        self.strict = bool(st.get("strict"))
        self.why = list(st.get("why", []))
        self.size = None
        self.lang = None


class Half(list):
    """Half of a rejected bundle, [(queue, item)], and the engine whose reply was rejected."""

    def __init__(self, origin: str, pairs):
        super().__init__(pairs)
        self.origin = origin


def _write_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------ scheduler
class Run:
    """Owns the queues and every file write (one thread); workers only call engines."""

    def __init__(self, slugs, engines, models, fake, parallel):
        self.slugs, self.models, self.fake, self.parallel = slugs, models, fake, max(1, parallel)
        self.state = RunState()
        self.pool = EnginePool(engines)
        self.budget = ClaudeBudget()
        self.queues = {"retry": [], "fresh": [], "sonnet": []}
        # halves of a rejected bundle, kept apart from the queues so they are not packed together again
        self.splits: collections.deque = collections.deque()     # Half bundles
        self.seq = 0
        self.open: dict[str, int] = collections.Counter()      # unsettled rows per scope
        self.queued: set = set()                               # (slug, shard) already queued
        self.inputs: collections.OrderedDict = collections.OrderedDict()
        self.order = {s: i for i, s in enumerate(slugs)}
        self.cats = categories()
        self.prio, self.other_band = priority_bands()
        self.want_lang = os.environ.get("JOBS_SUMMARY_LANG") or "en"
        self.summarised: set = set()                           # categories that have at least one summary
        self.reshard = True
        self.ran_shards: set = set()
        self.skipped = 0
        self.done_rows = 0
        self.failed = 0
        self.breaker: dict[str, int] = collections.Counter()
        self.bad_model = None
        self.status_at = 0.0

    # ---------------------------------------------------------- queueing
    def cat(self, slug):
        return self.cats.get(slug.split("--")[0], (None, False))

    def key(self, it: Item):
        cat, core = self.cat(it.slug)
        first = self.prio.get(it.slug.split("--")[0], self.other_band)     # base texts before anything else
        band = 0 if core else (1 if cat and cat not in self.summarised else 2)
        return (first, it.tier, band) + it.pos

    def load(self, slug: str, numbers, states: dict | None = None) -> list[Item]:
        """The waiting rows of these shards; settled shards count as skipped."""
        sdir = shards_root() / slug
        items = []
        for n in numbers:
            if (slug, n) in self.queued:
                continue
            self.queued.add((slug, n))
            inp = gates.read_json(sdir / f"{n}.in.json")
            if inp is None:
                continue
            scope = self.state.scope(slug)
            accepted, _, pending = (states or {}).get(n) or gates.row_state(scope, sdir, n, inp)
            self.done_rows += len(accepted)
            if accepted:
                self.summarised.add(self.cat(slug)[0])
            if not pending:
                self.skipped += 1
                continue
            st = gates.read_state(sdir, n)
            idx = {r["ref"]: i for i, r in enumerate(inp["rows"])}
            for ref in pending:
                tier = row_tier(inp.get("level", 1), int(scope.side.get(ref, {}).get("tok_est", 0)),
                                bool(scope.nodes.get(ref, {}).get("note")))
                items.append(Item(slug, n, ref, tier, (self.order.get(slug, 0), n, idx[ref]), st.get(ref, {})))
        return items

    def push(self, it: Item, queue: str | None = None) -> None:
        if queue is None:
            if all(e in it.tried or e in it.avoid for e in self.pool.names):
                it.avoid = []          # state kept from another engine list must not leave a row with no engine
            cheap = [e for e in it.tried if e != "sonnet"]
            if "sonnet" in it.tried:
                return self.give_up([it])
            if len(cheap) >= 2 or all(e in it.tried for e in self.pool.names):
                queue = "sonnet"
            else:
                queue = "retry" if it.tried or it.avoid else "fresh"
        self.seq += 1
        heapq.heappush(self.queues[queue], (self.key(it), self.seq, it))

    def add(self, items: list[Item]) -> None:
        for it in items:
            self.open[it.slug] += 1
        for it in items:
            self.push(it)

    def settle(self, slug: str) -> None:
        """One row of the scope is settled; when the whole level is, open the level above at once."""
        self.open[slug] -= 1
        if self.open[slug] or not self.reshard:
            return
        shards.make_scope(slug)
        self.add(self.load(slug, gates.shard_ids(shards_root() / slug)))

    # ---------------------------------------------------------- packing
    def row_of(self, it: Item) -> dict:
        k = (it.slug, it.shard)
        if k not in self.inputs:
            inp = gates.read_json(shards_root() / it.slug / f"{it.shard}.in.json")
            self.inputs[k] = {r["ref"]: r for r in inp["rows"]}
            while len(self.inputs) > 64:
                self.inputs.popitem(last=False)
        self.inputs.move_to_end(k)
        return self.inputs[k][it.ref]

    def lang_of(self, it: Item) -> str:
        """The language this row is asked in: Hebrew only when wanted and the node has Hebrew text."""
        if it.lang is None:
            he = self.want_lang == "he" and gates_he.has_hebrew(self.state.scope(it.slug).text(it.ref))
            it.lang = "he" if he else "en"
        return it.lang

    def size(self, it: Item) -> tuple[int, int]:
        if it.size is None:
            s = _compact(prompt_row("zzz", self.row_of(it), it.slug))
            it.size = (count_tokens(s), len(s.encode("utf-8")))
        return it.size

    def eligible(self, it: Item, engine: str) -> bool:
        if engine == "sonnet":
            return True
        if engine in it.avoid:
            return False
        if engine not in it.tried:
            return True
        # a plain gate failure may return to a tried engine when every other one is out for hours; a refusal never
        relax = float(os.environ.get("JOBS_RELAX_S", str(6 * 3600)))
        return not it.strict and all(self.pool.parked_for(e) > relax for e in self.pool.names if e not in it.tried)

    def bundle(self, engine: str, names, max_shards: int | None = None) -> list[tuple[str, Item]]:
        """The next rows for one call, best first, within the per-call row, token and byte limits."""
        out, stash, keys = [], [], set()
        tokens = nbytes = misses = 0
        for name in names:
            q = self.queues[name]
            while q and len(out) < shards.MAX_NODES and misses < FIT_MISSES:
                entry = heapq.heappop(q)
                it = entry[2]
                if not self.eligible(it, engine) or (max_shards is not None and (it.slug, it.shard) not in keys
                                                     and len(keys) >= max_shards):
                    stash.append((name, entry))
                    continue
                if out and self.lang_of(it) != self.lang_of(out[0][1]):      # one prompt, one language
                    stash.append((name, entry))
                    misses += 1
                    continue
                t, b = self.size(it)
                if out and (tokens + t > shards.MAX_TOKENS or nbytes + b > shards.MAX_BYTES):
                    stash.append((name, entry))
                    misses += 1
                    continue
                out.append((name, it))
                keys.add((it.slug, it.shard))
                tokens += t
                nbytes += b
        for name, entry in stash:
            heapq.heappush(self.queues[name], entry)
        return out

    def next_call(self):
        """(engine, [(queue, item)]) or None when nothing can be dispatched right now."""
        got = self.split_call()
        if got:
            return got
        sq = self.queues["sonnet"]
        cheap = len(self.queues["retry"]) + len(self.queues["fresh"])
        sonnet_ready = sq and not self.pool.parked_for("sonnet")
        if sonnet_ready and (len(sq) >= max(1, shards.MAX_NODES // 2) or not cheap):
            got = self.sonnet_call()
            if got:
                return got
        for eng in self.pool.free():
            got = self.bundle(eng, ("retry", "fresh"))
            if got:
                self.pool.used(eng)
                return eng, got
        if sq and not self.pool.parked_for("sonnet"):
            return self.sonnet_call()
        return None

    def split_call(self):
        """The first waiting half that an engine can take: the rejected engine, or one every row is eligible for."""
        for i, half in enumerate(self.splits):
            origin = half.origin
            if origin == "sonnet":
                if self.pool.parked_for("sonnet"):
                    continue
                engine = "sonnet"
            else:
                engine = next((e for e in self.pool.free()
                               if e == origin or all(self.eligible(it, e) for _, it in half)), None)
                if engine is None:
                    continue
                self.pool.used(engine)
            del self.splits[i]
            return engine, half
        return None

    def sonnet_call(self):
        room = fallback_room(self.state)
        if room < 1:
            stuck = [e[2] for e in self.queues["sonnet"]]
            self.queues["sonnet"] = []
            print(f"{len(stuck)} row(s) not sent to Sonnet (fallbacks {self.state.prior_fallbacks + self.state.fallbacks}"
                  f" of {self.state.prior_attempted + self.state.attempted} shards, ceiling {FALLBACK_CEILING:.0%})",
                  flush=True)
            for it in stuck:
                it.why = it.why + ["sonnet_ceiling"]
            self.give_up(stuck)
            return None
        got = self.bundle("sonnet", ("sonnet",), max_shards=room)
        return ("sonnet", got) if got else None

    # ---------------------------------------------------------- results
    def save_rows(self, items: list[Item], failed: bool = False) -> None:
        by = collections.defaultdict(list)
        for it in items:
            by[(it.slug, it.shard)].append(it)
        for (slug, n), its in by.items():
            sdir = shards_root() / slug
            st = gates.read_state(sdir, n)
            for it in its:
                st[it.ref] = {"tried": it.tried, "why": it.why,
                              **({"avoid": it.avoid} if it.avoid else {}),
                              **({"errors": it.errors} if it.errors else {}),
                              **({"strict": True} if it.strict else {}),
                              **({"failed": True} if failed else {})}
            _write_json(gates.state_path(sdir, n), st)

    def give_up(self, items: list[Item]) -> None:
        """Record rows on the failed-rows list; they no longer block their shard, parent or the apply step."""
        self.save_rows(items, failed=True)
        for it in items:
            append_jsonl(gates.failed_rows_path(), {"scope": it.slug, "shard": it.shard, "ref": it.ref, "why": it.why,
                                                    "engines": it.tried, "at": now_iso()})
            self.failed += 1
        for it in items:
            self.settle(it.slug)

    def write_outputs(self, accepted: list[tuple[Item, str]]) -> None:
        """Merge the new summaries into each shard's own output, keeping every row already there."""
        by = collections.defaultdict(dict)
        for it, summ in accepted:
            by[(it.slug, it.shard)][it.ref] = (summ, self.lang_of(it))
        for (slug, n), new in by.items():
            sdir = shards_root() / slug
            old = gates.read_json(sdir / f"{n}.out.json")
            rows = [r for r in (old or {}).get("rows", []) if isinstance(r, dict) and r.get("ref") not in new]
            rows += [{"ref": ref, "summary": s, "lang": lang} for ref, (s, lang) in new.items()]
            order = {r["ref"]: i for i, r in enumerate(gates.read_json(sdir / f"{n}.in.json")["rows"])}
            rows.sort(key=lambda r: order.get(r.get("ref"), len(order)))
            _write_json(sdir / f"{n}.out.json", {"rows": rows})

    def handle(self, engine: str, bundle: list, result) -> None:
        status, obj, detail, secs = result
        items = [it for _, it in bundle]
        members = collections.Counter((it.slug, it.shard) for it in items)
        if status == "denied":
            print(f"{engine}: Claude daily cap reached (JOBS_CLAUDE_DAILY_CAP); parked until midnight", flush=True)
            self.pool.block(engine, seconds_to_midnight())
            self.unsend(engine, bundle, members)
            return
        model = "fake" if self.fake else self.model(engine)
        attempt = 1 + max(len(it.tried) for it in items)
        row = {"scope": items[0].slug, "shard": items[0].shard, "engine": engine, "model": model, "attempt": attempt,
               "seconds": round(secs, 2), "at": now_iso(), "shards": len(members), "rows": len(items),
               "members": [[s, n, c] for (s, n), c in members.items()]}
        accepted, charged, split = [], [], False
        if status == "config_error":
            self.bad_model = f"{engine} rejected model {model!r}: {detail[:300]}"
            self.state.stop.set()                 # no new work, no retry, no Sonnet
            row["status"] = "engine_error"        # the ledger keeps its usual statuses
        elif status == "quota":
            row["status"] = status
            secs_out = reset_seconds(detail)
            self.pool.block(engine, secs_out)
            print(f"{engine} parked for {secs_out / 60:.0f} min (quota)", flush=True)
        elif status == "engine_error":
            row["status"] = status
        else:
            by = gates.reply_summaries(obj)
            ids = call_ids([(it.slug, it.ref) for it in items])
            listed = isinstance(obj, dict) and isinstance(obj.get("rows"), list)
            bad = gates.reply_rejection(obj, set(ids)) if listed else "bad_json"
            split = bool(bad) and len(items) > 1       # no row is charged: the halves are asked again
            whys = []
            for row_id, it in zip(ids, items):
                why = [bad] if bad else gates.row_problems(
                    by.get(row_id, []), it.ref, self.state.scope(it.slug), self.lang_of(it))
                if not why:
                    accepted.append((it, by[row_id][0]))
                    continue
                whys += why
                if not split:
                    it.why = why
                    it.strict = it.strict or bool(set(why) & gates.REFUSALS)
                    it.tried.append(engine)
                    it.avoid = []
                    charged.append(it)
            row["status"] = "bad_json" if bad == "bad_json" else ("gate_fail" if whys else "ok")
            if split:
                row["split"] = True
            row["rows_ok"] = len(accepted)
            if whys:
                row["why"] = sorted(collections.Counter(whys).items())
        # outputs and row state first, the ledger row after: a kill in between loses a count, never a summary
        if accepted:
            self.write_outputs(accepted)
        if charged:
            self.save_rows(charged)
        append_jsonl(ledger_path(), row)
        print(f"{items[0].slug}/{items[0].shard}+{len(members) - 1}: {engine} attempt {attempt} {row['status']} "
              f"{len(accepted)}/{len(items)} rows {secs:.1f}s"
              + (f" ({detail[:120]})" if detail and row["status"] != "ok" else ""), flush=True)
        if status == "config_error":
            return
        if status == "quota":
            self.unsend(engine, bundle, members)
            return
        if status == "engine_error":
            self.call_error(engine, bundle)
            return
        self.breaker[engine] = 0
        if split:
            if engine == "sonnet":
                self.state.fallbacks -= len(members)      # the halves are counted when they are sent
            mid = len(bundle) // 2
            self.splits += [Half(engine, bundle[:mid]), Half(engine, bundle[mid:])]
            return
        for it, _ in accepted:
            self.done_rows += 1
            self.summarised.add(self.cat(it.slug)[0])
        for it, _ in accepted:
            self.settle(it.slug)
        for it in charged:
            self.push(it)

    def unsend(self, engine: str, bundle: list, members) -> None:
        """Nothing was asked of the rows: back where they were, and Sonnet's share is returned."""
        if engine == "sonnet":
            self.state.fallbacks -= len(members)
        if isinstance(bundle, Half):
            self.splits.appendleft(bundle)
            return
        for name, it in bundle:
            self.push(it, name)

    def call_error(self, engine: str, bundle: list) -> None:
        """The call itself failed (exit code, timeout): the rows go elsewhere and are charged an attempt only when
        every engine has failed them; an engine that keeps failing is rested."""
        self.breaker[engine] += 1
        if self.breaker[engine] >= BREAKER_ERRORS:
            rest = min(7200, 900 * 2 ** (self.breaker[engine] - BREAKER_ERRORS))
            self.pool.block(engine, rest)
            print(f"{engine}: {self.breaker[engine]} failed calls in a row; rested for {rest / 60:.0f} min", flush=True)
        charged = []
        for name, it in bundle:
            it.errors += 1
            if engine == "sonnet":
                if it.errors >= 3:
                    it.tried.append(engine)
            else:
                it.avoid.append(engine)
                if all(e in it.avoid or e in it.tried for e in self.pool.names):
                    it.tried.append(engine)
                    it.avoid = []
                    it.errors = 0
            charged.append(it)
        self.save_rows(charged)
        for name, it in bundle:
            self.push(it, name if engine == "sonnet" and "sonnet" not in it.tried else None)

    def model(self, engine: str) -> str:
        return {"sonnet": SONNET_MODEL, "haiku": HAIKU_MODEL}.get(engine) or self.models[engine]

    def write_status(self, inflight: int, force: bool = False) -> None:
        path = os.environ.get("JOBS_STATUS") or (None if self.fake else str(WORK_DIR / "status.json"))
        if not path or (not force and time.time() - self.status_at < 15):
            return
        self.status_at = time.time()
        _write_json(Path(path), {
            "at": now_iso(), "rows_done": self.done_rows, "rows_waiting": sum(self.open.values()),
            "rows_failed_this_run": self.failed, "calls_in_flight": inflight,
            "parked": {e: time.strftime("%F %T", time.localtime(t)) for e, t in self.pool.blocked.items()
                       if t > time.time()}})

    # ---------------------------------------------------------- loop
    def loop(self) -> None:
        inflight: dict = {}
        said = False
        with ThreadPoolExecutor(max_workers=self.parallel) as ex:
            while True:
                while not self.state.stop.is_set() and len(inflight) < self.parallel:
                    call = self.next_call()
                    if call is None:
                        break
                    engine, bundle = call
                    said = False
                    keys = {(it.slug, it.shard) for _, it in bundle}
                    self.ran_shards |= keys
                    new = keys - self.state.seen
                    self.state.seen |= new
                    self.state.attempted += len(new)
                    if engine == "sonnet":
                        self.state.fallbacks += len(keys)
                    ids = call_ids([(it.slug, it.ref) for _, it in bundle])
                    rows = [dict(self.row_of(it), id=i, work=it.slug, shard=it.shard, stage=len(it.tried),
                                 lang=self.lang_of(it))
                            for i, (_, it) in zip(ids, bundle)]
                    model = "fake" if self.fake else self.model(engine)
                    fut = ex.submit(call_engine, engine, model, rows, self.fake, self.budget, self.state.stop)
                    inflight[fut] = (engine, bundle)
                self.write_status(len(inflight))
                if inflight:
                    done, _ = wait(list(inflight), timeout=60, return_when=FIRST_COMPLETED)
                    for fut in done:
                        engine, bundle = inflight.pop(fut)
                        self.handle(engine, bundle, fut.result())
                    continue
                if self.state.stop.is_set() or not (self.splits or any(self.queues.values())):
                    break
                pause = self.pool.next_reset()
                if not pause:
                    if self.next_call_possible():
                        continue
                    raise RuntimeError("rows are waiting but no engine can take them and none is parked")
                if not said:
                    print(f"engines parked; waiting {pause / 60:.0f} min for the next reset", flush=True)
                    said = True
                    self.write_status(0, force=True)
                time.sleep(min(pause, float(os.environ.get("JOBS_QUOTA_POLL_S", "30"))))
        self.write_status(0, force=True)

    def next_call_possible(self) -> bool:
        """A reset that passed between the dispatch attempt and now."""
        sonnet = self.queues["sonnet"] and not self.pool.parked_for("sonnet")
        free = self.pool.free()
        half = any(not self.pool.parked_for("sonnet") if h.origin == "sonnet" else h.origin in free for h in self.splits)
        return bool(sonnet) or half or any(self.eligible(e[2], n) for q in ("retry", "fresh") for e in self.queues[q]
                                   for n in self.pool.free())


# ------------------------------------------------------------------ main
def ordered_shards(slugs):
    out = []
    for s in slugs:
        d = shards_root() / s
        out += [(s, n) for n in gates.shard_ids(d)] if d.is_dir() else []
    return out


def take_lock():
    """One real run at a time: an exclusive lock held for the life of the process. None when another holds it."""
    path = Path(os.environ.get("JOBS_LOCK") or WORK_DIR / "runner.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def run(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="run.sh")
    ap.add_argument("--scope")
    ap.add_argument("--list")
    ap.add_argument("--engine", choices=["agy", "cursor", "fake"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--parallel", type=int, default=1)
    args = ap.parse_args(argv)
    engine = args.engine or os.environ.get("JOBS_ENGINE") or "agy"
    if engine not in ("agy", "cursor", "fake"):
        raise SystemExit(f"unknown engine {engine!r}")
    os.environ["JOBS_ENGINE"] = engine        # fake selects the fake shard and ledger dirs
    fake = engine == "fake"
    if (os.environ.get("JOBS_SUMMARY_LANG") or "en") not in LANGS:
        raise SystemExit(f"JOBS_SUMMARY_LANG must be one of {LANGS}; got {os.environ['JOBS_SUMMARY_LANG']!r}")
    engines = pool_engines(None if fake else engine)
    models = {}
    lock = None
    if not fake:
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        lock = take_lock()
        if lock is None:
            print(f"STOP (exit {EXIT_LOCKED}): another summary run holds the lock", file=sys.stderr)
            return EXIT_LOCKED
        for eng in PICKS:
            if eng in engines:
                models[eng] = engine_model(eng)
        if "haiku" in engines:
            models["haiku"] = HAIKU_MODEL
        print("models: " + ", ".join(f"{e}={m}" for e, m in models.items()), flush=True)
    try:
        return _run_selection(args, engines, models, fake)
    finally:
        if lock:
            lock.close()


def _run_selection(args, engines, models, fake) -> int:
    slugs = selection(args)
    job = Run(slugs, engines, models, fake, args.parallel)
    print(f"engines: {', '.join(engines)}", flush=True)
    states = {}
    for i, s in enumerate(slugs, 1):
        states[s] = {}
        shards.make_scope(s, states=states[s])
        if not i % 2000:
            print(f"scanned {i} of {len(slugs)} scopes", flush=True)
    wanted = collections.defaultdict(list)
    ordered = ordered_shards(slugs)
    if args.limit is not None or args.offset:
        ordered = ordered[args.offset:None if args.limit is None else args.offset + args.limit]
        job.reshard = args.limit is None
    for s, n in ordered:
        if args.fresh:
            (shards_root() / s / f"{n}.out.json").unlink(missing_ok=True)
            gates.state_path(shards_root() / s, n).unlink(missing_ok=True)
        wanted[s].append(n)
    items = []
    for s, numbers in wanted.items():       # all scopes first: the order depends on which categories have summaries
        items += job.load(s, numbers, None if args.fresh else states.pop(s, None))
    print(f"rows: done {job.done_rows} waiting {len(items)}", flush=True)
    job.add(items)
    job.loop()
    if args.limit is not None:
        shards.make_selection(slugs)
    print(f"ran: {len(job.ran_shards)} skipped: {job.skipped}")
    if job.bad_model:
        print(f"STOP (exit {EXIT_CONFIG}): invalid model configuration: {job.bad_model}", file=sys.stderr)
        return EXIT_CONFIG
    if job.failed:
        print(f"{job.failed} row(s) still failing, on the failed-rows list", file=sys.stderr)
        return EXIT_FAILED_ROWS
    return 0


if __name__ == "__main__":
    sys.exit(run())
