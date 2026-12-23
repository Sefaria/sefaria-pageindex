"""Scope tree nodes, the caps and the splitting rule (plan: "Scope tree and splitting rule").

A leaf scope's tree must have depth <= 6, <= 4,000 nodes and an outline <= 40,000 tokens. Otherwise the scope splits
along the work's own top section, recursively:
  * named sections (SchemaNode children such as books, tractates, laws, or the perakim of a by-perek tree)
    become one child scope each;
  * numbered sections (chapters, simanim, amudim, ...) are packed greedily into contiguous ranges that fit
    (the halakhic giants: "per section and then by contiguous siman ranges"); a range scope gets a synthetic
    root whose heading is a range ref ("Kaf HaChayim on Shulchan Arukh, Orach Chayim 1-50");
  * a Talmud tractate over the cap splits per perek (its by-perek tree), not per amud range;
  * a citation unit (a leaf segment) is never split.
Child scopes are named `<parent-slug>--<child-slug>`.

Outline tokens = tiktoken o200k_base count of the outline rendering (one line per node: two spaces of indentation
per level below the scope root + the heading text) + 80 per internal node that will get a summary (internal, not a
verse-anchor, and >= 400 tokens of text under it). The text-token count under a node is an ESTIMATE from characters
(the only place we estimate instead of counting): he_chars / chars-per-token + en_chars / chars-per-token, with the
measured ratios read from reports/hebrew-tokens.md (vocalised Hebrew when the segment carries nikkud, else
unvocalised).
"""
import hashlib
from collections import deque
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOKENS_REPORT = REPO / "reports" / "hebrew-tokens.md"

MAX_DEPTH = 6
MAX_NODES = 4000
MAX_OUTLINE_TOKENS = 40000
SUMMARY_RESERVE = 80
SUMMARY_MIN_TOKENS = 400
WRAPPER_COST = 20 + SUMMARY_RESERVE   # outline line of a range root + its own reserve (estimate)
MAX_SLUG = 200

NIKKUD = re.compile("[֑-ׇ]")

_ratios = None
_enc = None


def ratios(path=TOKENS_REPORT) -> dict:
    """Measured chars/token from reports/hebrew-tokens.md (cached)."""
    global _ratios
    if _ratios is None:
        text = Path(path).read_text(encoding="utf-8")
        out = {}
        for key, label in (("he_voc", "hebrew vocalised"), ("he_unvoc", "hebrew unvocalised"),
                           ("en", "english")):
            m = re.search(rf"^{label} chars/token: ([0-9.]+)$", text, re.M)
            if not m:
                raise RuntimeError(f"{path}: missing '{label} chars/token'")
            out[key] = float(m.group(1))
        _ratios = out
    return _ratios


def encoder():
    global _enc
    if _enc is None:
        import tiktoken
        _enc = tiktoken.get_encoding("o200k_base")
    return _enc


def count_tokens(text: str) -> int:
    return len(encoder().encode_ordinary(text))


def est_text_tokens(he: str, en: str, langs=("he", "en")) -> float:
    """Estimated tokens of one leaf's main text + second text (see module docstring), each at the rate of its own
    language: `langs` differs from (Hebrew, English) for a book written in another language."""
    r = ratios()
    return sum(len(t) / r["en" if lang != "he" else "he_voc" if NIKKUD.search(t) else "he_unvoc"]
               for t, lang in zip((he, en), langs) if t)


def slugify(text: str) -> str:
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9.]+", "-", t.lower())
    t = re.sub(r"-{2,}", "-", t).strip("-.")
    if not t:
        t = "x-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    if len(t) > 80:
        t = t[:70].rstrip("-.") + "-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return t


def cap_slug(slug: str) -> str:
    if len(slug) <= MAX_SLUG:
        return slug
    return slug[:MAX_SLUG - 9].rstrip("-.") + "-" + hashlib.sha1(slug.encode("utf-8")).hexdigest()[:8]


@dataclass(eq=False)
class Node:
    """One heading of a scope tree. Leaves carry text; internal nodes carry kids.

    kind: 'root' | 'schema' (named section) | 'seq' (numbered section or segment) | 'perek' | 'range'
    rel / he_rel: the label after the parent's ref for 'seq' nodes ("1:2", "2a"); used to name ranges.
    """
    ref: str
    he_ref: str = ""
    kind: str = "seq"
    rel: str = ""
    he_rel: str = ""
    slug_part: str = ""
    kids: list = field(default_factory=list)
    he: str = ""
    en: str = ""
    leaf: bool = False
    anchor: bool = False
    he_fill: str = ""          # the version this leaf's text was filled from, when it is not the chosen version
    en_fill: str = ""
    langs: tuple = ("he", "en")    # languages of the main text and of the second text
    # filled by finalize()
    he_chars: int = 0
    en_chars: int = 0
    tok: float = 0.0
    n: int = 1
    depth: int = 1
    resv: int = 0

    def __post_init__(self):
        self.ref = self.ref.strip()
        self.he_ref = self.he_ref.strip()


def finalize_tree(root: Node) -> Node:
    """Iterative post-order finalize of a whole tree (no recursion limit worries, each node once)."""
    stack = [(root, False)]
    while stack:
        node, done = stack.pop()
        if not done:
            stack.append((node, True))
            for k in node.kids:
                stack.append((k, False))
            continue
        if not node.kids:
            if node.leaf:
                node.he_chars, node.en_chars = len(node.he), len(node.en)
                node.tok = est_text_tokens(node.he, node.en, node.langs)
            node.n, node.depth, node.resv = 1, 1, 0
        else:
            node.he_chars = sum(k.he_chars for k in node.kids)
            node.en_chars = sum(k.en_chars for k in node.kids)
            node.tok = sum(k.tok for k in node.kids)
            node.n = 1 + sum(k.n for k in node.kids)
            node.depth = 1 + max(k.depth for k in node.kids)
            node.resv = sum(k.resv for k in node.kids) + (
                1 if (not node.anchor and node.tok >= SUMMARY_MIN_TOKENS) else 0)
    return root


def walk(root: Node, base_level: int = 1):
    """Pre-order (document order) yield of (node, level)."""
    stack = [(root, base_level)]
    while stack:
        node, level = stack.pop()
        yield node, level
        for k in reversed(node.kids):
            stack.append((k, level + 1))


def outline_text(root: Node, base_level: int = 1) -> str:
    return "\n".join("  " * (lv - 1) + n.ref for n, lv in walk(root, base_level))


def outline_tokens(root: Node) -> int:
    """Outline rendering tokens + the summary reserve."""
    return count_tokens(outline_text(root)) + SUMMARY_RESERVE * root.resv


def breaches(root: Node) -> list:
    """Names of the caps this scope breaks ('depth', 'node-cap', 'outline-cap'); counts the outline only when
    the cheap caps hold."""
    out = []
    if root.depth > MAX_DEPTH:
        out.append("depth")
    if root.n > MAX_NODES:
        out.append("node-cap")
    if not out and outline_tokens(root) > MAX_OUTLINE_TOKENS:
        out.append("outline-cap")
    return out


def fits(root: Node) -> bool:
    return not breaches(root)


@dataclass
class Scope:
    slug: str
    node: Node
    layout: str = "default"          # default | by-perek
    parent: str = ""
    range: bool = False
    over: list = field(default_factory=list)


def range_ref(first: Node, last: Node) -> tuple:
    """(ref, he_ref) for a synthetic range node over consecutive siblings."""
    def tail(a, b, attr, rel_a, rel_b):
        # "1:2" .. "1:9" -> "1:2-9"; "1:2" .. "3:1" -> "1:2-3:1"
        if ":" in rel_a and ":" in rel_b and rel_a.rsplit(":", 1)[0] == rel_b.rsplit(":", 1)[0]:
            return rel_b.rsplit(":", 1)[1]
        return rel_b
    ref = first.ref + "-" + tail(first, last, "ref", first.rel, last.rel)
    he = (first.he_ref + "-" + tail(first, last, "he_ref", first.he_rel, last.he_rel)) if first.he_ref else ""
    return ref, he


def _kid_outline_cost(kid: Node) -> int:
    return count_tokens(outline_text(kid, 2)) + 1


class Planner:
    def __init__(self):
        self.scopes = []
        self.used = set()

    def _slug(self, parent_slug: str, part: str) -> str:
        base = cap_slug(f"{parent_slug}--{part}")
        s, i = base, 2
        while s in self.used:
            s = cap_slug(f"{parent_slug}--{part}-{i}")
            i += 1
        self.used.add(s)
        return s

    def add(self, slug, node, layout, parent, is_range=False):
        self.used.add(slug)
        self.scopes.append(Scope(slug, node, layout, parent, is_range, breaches(node)))

    def split(self, node: Node, slug: str, layout: str, parent: str = ""):
        if fits(node):
            self.add(slug, node, layout, parent)
            return
        if not node.kids:
            self.add(slug, node, layout, parent)   # cannot split a citation unit: reported as over cap
            return
        run = []
        for kid in node.kids:
            if kid.kind == "seq":
                run.append(kid)
                continue
            self.pack(run, slug, layout)
            run = []
            self.split(kid, self._slug(slug, kid.slug_part), layout, slug)
        self.pack(run, slug, layout)

    def _flush(self, group, slug, layout):
        if not group:
            return
        if len(group) == 1:
            kid = group[0]
            self.add(self._slug(slug, kid.slug_part), kid, layout, slug)
            return
        first, last = group[0], group[-1]
        ref, he = range_ref(first, last)
        w = finalize_shallow(Node(ref=ref, he_ref=he, kind="range", kids=list(group)))
        self.add(self._slug(slug, f"{first.slug_part}-to-{last.slug_part}"), w, layout, slug, True)

    def pack(self, run, slug, layout):
        """Greedy contiguous ranges over numbered siblings; a kid too big alone is split by itself."""
        group, cost, nodes, depth = [], 0, 1, 1
        queue = deque(run)
        while queue:
            kid = queue.popleft()
            if not fits(kid):
                self._flush(group, slug, layout)
                group, cost, nodes, depth = [], 0, 1, 1
                self.split(kid, self._slug(slug, kid.slug_part), layout, slug)
                continue
            kc = _kid_outline_cost(kid) + SUMMARY_RESERVE * kid.resv
            est_cost = cost + kc + WRAPPER_COST
            if group and (nodes + kid.n > MAX_NODES or max(depth, kid.depth + 1) > MAX_DEPTH
                          or est_cost > MAX_OUTLINE_TOKENS):
                self._flush_checked(group, slug, layout)
                group, cost, nodes, depth = [], 0, 1, 1
                queue.appendleft(kid)
                continue
            group.append(kid)
            cost += kc
            nodes += kid.n
            depth = max(depth, kid.depth + 1)
        self._flush_checked(group, slug, layout)

    def _flush_checked(self, group, slug, layout):
        """Flush a packed group; if the exact count says it is over (additive estimate drift), halve it."""
        if len(group) > 1:
            first, last = group[0], group[-1]
            ref, he = range_ref(first, last)
            probe = Node(ref=ref, kind="range", kids=list(group))
            finalize_shallow(probe)
            if not fits(probe):
                mid = len(group) // 2
                self._flush_checked(group[:mid], slug, layout)
                self._flush_checked(group[mid:], slug, layout)
                return
        self._flush(group, slug, layout)


def finalize_shallow(node: Node) -> Node:
    node.he_chars = sum(k.he_chars for k in node.kids)
    node.en_chars = sum(k.en_chars for k in node.kids)
    node.tok = sum(k.tok for k in node.kids)
    node.n = 1 + sum(k.n for k in node.kids)
    node.depth = 1 + max(k.depth for k in node.kids)
    node.resv = sum(k.resv for k in node.kids) + (1 if (not node.anchor and node.tok >= SUMMARY_MIN_TOKENS) else 0)
    return node


def plan(root: Node, slug: str, perek_root: Node = None) -> list:
    """Leaf scopes for one work. `root` is the default (amud / book) tree, `perek_root` the optional by-perek tree
    over the same leaves."""
    p = Planner()
    if fits(root):
        p.add(slug, root, "default", "")
        if perek_root is not None and fits(perek_root):
            p.add(slug + "-by-perek", perek_root, "by-perek", "")
    elif perek_root is not None:
        p.split(perek_root, slug, "by-perek")
    else:
        p.split(root, slug, "default")
    return p.scopes
