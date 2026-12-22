"""Shared helpers for the summary job: paths, scope loading, selection, tokens, Hebrew normalisation, ledger."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCOPES_DIR = Path(os.environ.get("JOBS_SCOPES_DIR") or REPO / "data" / "scopes")
CONFIG = REPO / "config"
PROMPT_PATH = Path(__file__).resolve().parent / "prompt.md"
PROMPT_HE_PATH = Path(__file__).resolve().parent / "prompt.he.md"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.json"

MAX_NODES = 35
MAX_TOKENS = 40_000
MAX_BYTES = 100_000      # keeps the whole prompt under the 128 KB single-argument limit of the engines
MIN_NODE_TOKENS = 400
MAX_WORDS = 60
# Hebrew joins prefixes (and, the, in, that) to the next word, so the same content takes about a quarter fewer
# words: the prompt asks for 25-35 and at most 45, against 35-45 and at most 55 in English
MAX_WORDS_HE = 50
FAIL_SHARD_RATE = 0.05
JUDGE_RATE = 0.02
JUDGE_SCOPE_FAIL = 0.10
FALLBACK_CEILING = 0.02


def fake_mode() -> bool:
    return os.environ.get("JOBS_ENGINE") == "fake"


def shards_root(fake: bool | None = None) -> Path:
    env = os.environ.get("JOBS_SHARDS_DIR")
    if env:
        return Path(env)
    fake = fake_mode() if fake is None else fake
    return REPO / "data" / ("shards-fake" if fake else "shards")


def ledger_path(fake: bool | None = None) -> Path:
    env = os.environ.get("JOBS_LEDGER")
    if env:
        return Path(env)
    fake = fake_mode() if fake is None else fake
    return REPO / "data" / ("ledger.fake.jsonl" if fake else "ledger.jsonl")


def apply_ledger_path() -> Path:
    return Path(os.environ.get("JOBS_APPLY_LEDGER") or REPO / "data" / "apply-ledger.jsonl")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:   # one write call per row: safe across threads and processes
        f.write(line)


def read_jsonl(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    out = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    return out


# ------------------------------------------------------------------ tokens
_enc = None


def count_tokens(text: str) -> int:
    global _enc
    if _enc is None:
        import tiktoken
        _enc = tiktoken.get_encoding("o200k_base")
    return len(_enc.encode(text, disallowed_special=()))


# ------------------------------------------------------------------ Hebrew
_NIKKUD = re.compile(r"[֑-ׇ]")
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")
_HEB_WORD = re.compile(r"[א-ת]+")


def hebrew_words(text: str) -> set[str]:
    """Hebrew/Aramaic words of text with nikkud, cantillation, maqaf, geresh and punctuation stripped, finals folded."""
    t = text.replace("\u05BE", " ")          # maqaf joins words and sits inside the nikkud range
    t = _NIKKUD.sub("", t).replace("\u05F3", "").replace("\u05F4", "")
    return {w.translate(_FINALS) for w in _HEB_WORD.findall(t)}


# ------------------------------------------------------------------ scopes
class Scope:
    """One scope: tree + sidecar + markdown, with the derived node classification."""

    def __init__(self, slug: str, scopes_dir: Path | None = None):
        self.slug = slug
        self.dir = Path(scopes_dir or SCOPES_DIR)
        self.tree_path = self.dir / f"{slug}.tree.json"
        self.tree = json.loads(self.tree_path.read_text(encoding="utf-8"))
        self.side = {}
        for ln in (self.dir / f"{slug}.sidecar.jsonl").read_text(encoding="utf-8").splitlines():
            if ln.strip():
                r = json.loads(ln)
                self.side[r["ref"]] = r
        self._lines = None
        self.nodes = {}        # ref -> tree node
        self.parent_anchor = {}  # ref -> True when inside an anchor subtree
        self.order = []        # refs in document order
        for top in self.tree["structure"]:
            self._index(top, False)

    def _index(self, node, in_anchor):
        ref = node["title"]
        self.nodes[ref] = node
        self.order.append(ref)
        anchor = in_anchor or bool(self.side.get(ref, {}).get("anchor"))
        self.parent_anchor[ref] = anchor
        for c in node.get("nodes", []):
            self._index(c, anchor)

    @property
    def lines(self):
        if self._lines is None:
            self._lines = (self.dir / f"{self.slug}.md").read_text(encoding="utf-8").splitlines()
        return self._lines

    def is_leaf(self, ref) -> bool:
        return not self.nodes[ref].get("nodes")

    def summarisable(self, ref) -> bool:
        """Internal node, not inside a commentary anchor, with at least MIN_NODE_TOKENS of text beneath it."""
        s = self.side.get(ref)
        if s is None or self.is_leaf(ref) or self.parent_anchor[ref]:
            return False
        return int(s.get("tok_est", 0)) >= MIN_NODE_TOKENS

    def text(self, ref, strip_headings=True) -> str:
        s = self.side[ref]
        chunk = self.lines[s["line_start"] - 1:s["line_end"]]
        if strip_headings:
            chunk = [ln for ln in chunk if not ln.startswith("#")]
        return "\n".join(ln for ln in chunk if ln.strip())

    def height(self, ref, _memo=None) -> int:
        """0 for a node that is not summarised, else 1 + the highest summarised child."""
        memo = _memo if _memo is not None else {}
        if ref in memo:
            return memo[ref]
        if not self.summarisable(ref):
            memo[ref] = 0
            return 0
        h = 1 + max([self.height(c["title"], memo) for c in self.nodes[ref].get("nodes", [])] or [0])
        memo[ref] = h
        return h

    def children(self, ref):
        return [c["title"] for c in self.nodes[ref].get("nodes", [])]


def _core_titles(cfg: Path) -> list:
    p = Path(cfg) / "works.core.txt"
    return [ln.partition("\t")[0] for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()] if p.exists() else []


def scope_slugs_for_list(name: str, config_dir: Path | None = None, scopes_dir: Path | None = None) -> list[str]:
    """Scope slugs of a works list, core-first (config/works.core.txt order, then the rest in list order)."""
    from corpus import gen
    from corpus import select as sel
    cfg = Path(config_dir or CONFIG)
    titles = [t for t, _ in sel.read_list(name, cfg)]
    core = [t for t in _core_titles(cfg) if t in set(titles)] if name != "core" else []
    ordered = core + [t for t in titles if t not in set(core)]
    sdir = Path(scopes_dir or SCOPES_DIR)
    out = []
    for t in ordered:
        rec = gen.read_scopes_json(sdir, gen.work_slug(t, cfg))
        if not rec:
            continue
        for s in rec.get("scopes", []):
            if (sdir / f"{s['slug']}.tree.json").exists():
                out.append(s["slug"])
    return out


def selection(args) -> list[str]:
    if getattr(args, "list", None):
        return scope_slugs_for_list(args.list)
    if getattr(args, "scope", None):
        return list(args.scope) if isinstance(args.scope, list) else [args.scope]
    raise SystemExit("give --scope <slug> or --list <name>")


def sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def load_claude_env() -> dict:
    """Environment for a claude call: sources ~/.config/sefaria-pageindex/claude.env when it exists. Never printed."""
    env = dict(os.environ)
    p = Path(os.environ.get("JOBS_CLAUDE_ENV") or Path.home() / ".config" / "sefaria-pageindex" / "claude.env")
    if p.exists():
        for ln in p.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, _, v = ln.partition("=")
                env[k.strip().removeprefix("export ").strip()] = v.strip().strip("'\"")
    return env
