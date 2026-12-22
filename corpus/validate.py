"""Scope validator: refuses anything the vendored PageIndex parser would misread, or that breaks the caps.

Rules (each violation prints `rule: <name> <file>:<line>: <message>`):
  first-line      line 1 is not `# <title>`
  level-jump      heading levels not contiguous (a level jumps down by more than one) or a second level-1 heading
  depth           a would-be heading deeper than 6 (`#######`), or a sidecar level above 6
  setext          a body line that is only `-`s or `=`s
  bold-line       a standalone `**bold**` line (the parser turns it into a level-1 node)
  hash-line       a body line starting with `#` that is not one of the scope's headings
  fence           a line starting with ``` or ~~~
  tiling          the sidecar's node line ranges do not tile the file exactly (or do not match the headings)
  unknown-ref     a heading differs from its sidecar ref, or the ref is not a ref of the work
  duplicate-ref   two nodes of one scope share a ref (node identity is the ref)
  node-cap        more than 4,000 nodes
  outline-cap     outline (+ summary reserve) above 40,000 tokens
                  (both caps leave out the amud grouping nodes, sidecar `amud`: they add no text and the scope split
                  is planned without them)
  parser-mismatch the vendored md_to_tree (no summaries, no thinning) disagrees with the sidecar on the nodes
  sidecar-missing no `<name>.sidecar.jsonl` next to the markdown (the sidecar rules cannot run)
The work of a scope is read from `<work-slug>.scopes.json` in the same folder (work slug = file stem before the first
`--`, without a trailing `-by-perek` / `-by-parasha`); without it only the heading/ref equality is checked.
"""
import asyncio
import contextlib
import io
import json
import re
from pathlib import Path

from corpus import split as sp

HEADER = re.compile(r"^(#{1,6})\s+(.+)$")
BOLD = re.compile(r"^\*\*(.+?)\*\*\s*$")
SETEXT = re.compile(r"^(?:-+|=+)$")


class Violation:
    def __init__(self, rule, path, line, msg):
        self.rule, self.path, self.line, self.msg = rule, str(path), line, msg

    def __str__(self):
        return f"rule: {self.rule} {self.path}:{self.line}: {self.msg}"


def work_scopes_json(path: Path):
    stem = Path(path).name
    stem = stem[:-3] if stem.endswith(".md") else stem
    slug = stem.split("--")[0]
    for suffix in ("-by-perek", "-by-parasha"):
        if slug.endswith(suffix):
            slug = slug[: -len(suffix)]
    p = Path(path).parent / f"{slug}.scopes.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            return None
    return None


def known_ref(ref: str, work) -> bool:
    if not ref or ref != ref.strip() or "\n" in ref:
        return False
    if work is None:
        return True
    if ref == work or ref.startswith(work + " ") or ref.startswith(work + ","):
        return True
    # a by-perek heading `Chapter 1; Name (Work 2a:1-13a:15)`: the wholeRef inside may spell the work a little
    # differently (Rif Taanit / Rif Ta'anit), so compare without punctuation and case
    m = re.search(r"\((.+)\)$", ref)
    if m:
        norm = lambda t: re.sub(r"[^0-9a-z]", "", t.lower())
        inner, w = norm(m.group(1)), norm(work)
        return inner.startswith(w)
    return False


def load_sidecar(md_path: Path):
    p = md_path.with_name(md_path.name[:-3] + ".sidecar.jsonl") if md_path.name.endswith(".md") else None
    if p is None or not p.exists():
        return None
    return [json.loads(l) for l in p.read_text(encoding="utf-8").split("\n") if l.strip()]


def row_tokens(r: dict) -> float:
    if "tok_est" in r:
        return r["tok_est"]
    rt = sp.ratios()
    return r["he_chars"] / rt["he_voc"] + r["en_chars"] / rt["en"]


def without_amuds(rows) -> list:
    """The rows as the node and outline caps count them: the amud grouping rows of a by-perek tree left out, and
    what they hold one level up."""
    out, open_ = [], []          # levels of the open amud rows
    for r in rows:
        while open_ and r["level"] <= open_[-1]:
            open_.pop()
        if r.get("amud"):
            open_.append(r["level"])
        else:
            out.append(dict(r, level=r["level"] - len(open_)) if open_ else r)
    return out


def sidecar_outline_tokens(rows) -> int:
    text = "\n".join("  " * (r["level"] - 1) + r["ref"] for r in rows)
    reserve = sum(1 for r in rows if not r["leaf"] and not r.get("anchor") and row_tokens(r) >= sp.SUMMARY_MIN_TOKENS)
    return sp.count_tokens(text) + sp.SUMMARY_RESERVE * reserve


def parser_nodes(md_path: Path) -> list:
    """[(title, line_num, level)] from the vendored md_to_tree (no summaries, no thinning)."""
    from vendor.pageindex.page_index_md import md_to_tree
    with contextlib.redirect_stdout(io.StringIO()):
        tree = asyncio.run(md_to_tree(str(md_path), if_thinning=False, if_add_node_summary="no"))
    out = []

    def rec(nodes, level):
        for n in nodes:
            out.append((n["title"], n["line_num"], level))
            rec(n.get("nodes", []), level + 1)

    rec(tree["structure"], 1)
    return out


def validate_file(md_path) -> list:
    md_path = Path(md_path)
    v = []
    text = md_path.read_text(encoding="utf-8")
    lines = text.split("\n")
    nlines = len(lines) - 1 if text.endswith("\n") else len(lines)
    rows = load_sidecar(md_path)
    scopes = work_scopes_json(md_path)
    work = scopes["work"] if scopes else None
    if rows is None:
        v.append(Violation("sidecar-missing", md_path, 0, "no sidecar next to the markdown"))
    starts = {r["line_start"] for r in rows} if rows else None

    if not (lines and lines[0].startswith("# ") and lines[0][2:].strip()):
        v.append(Violation("first-line", md_path, 1, "the file must start with '# <scope title>'"))

    headings = []          # (line, level, title)
    for i in range(1, nlines + 1):
        s = lines[i - 1].strip()
        if not s:
            continue
        if s.startswith("```") or s.startswith("~~~"):
            v.append(Violation("fence", md_path, i, "code fence"))
            continue
        m = HEADER.match(s)
        if m:
            if starts is not None and i not in starts:
                v.append(Violation("hash-line", md_path, i, "body line that reads as a heading"))
            else:
                headings.append((i, len(m.group(1)), m.group(2).strip()))
            continue
        if s.startswith("#"):
            if re.match(r"^#{7,}\s", s):
                v.append(Violation("depth", md_path, i, "heading deeper than level 6"))
            else:
                v.append(Violation("hash-line", md_path, i, "body line starting with '#'"))
            continue
        if SETEXT.match(s):
            v.append(Violation("setext", md_path, i, "setext underline line"))
        elif BOLD.match(s):
            v.append(Violation("bold-line", md_path, i, "standalone bold line"))

    prev = 0
    for (i, lv, _t) in headings:
        if prev and (lv > prev + 1 or lv == 1):
            v.append(Violation("level-jump", md_path, i,
                               "second level-1 heading" if lv == 1 else f"level {prev} then {lv}"))
        prev = lv
    if headings and max(h[1] for h in headings) > sp.MAX_DEPTH:
        v.append(Violation("depth", md_path, headings[0][0], "depth above 6"))

    if rows is not None:
        if any(r["level"] > sp.MAX_DEPTH for r in rows):
            v.append(Violation("depth", md_path, 0, "sidecar level above 6"))
        if len(headings) != len(rows):
            v.append(Violation("tiling", md_path, 0, f"{len(headings)} headings vs {len(rows)} sidecar rows"))
        seen = {}
        for k, r in enumerate(rows):
            h = headings[k] if k < len(headings) else None
            if h is not None:
                if h[0] != r["line_start"]:
                    v.append(Violation("tiling", md_path, h[0], f"heading at line {h[0]}, sidecar line_start "
                                                                f"{r['line_start']}"))
                if h[2] != r["ref"]:
                    v.append(Violation("unknown-ref", md_path, h[0], f"heading {h[2]!r} != sidecar ref "
                                                                     f"{r['ref']!r}"))
                if h[1] != r["level"]:
                    v.append(Violation("tiling", md_path, h[0], f"heading level {h[1]} != sidecar level "
                                                                f"{r['level']}"))
            if not known_ref(r["ref"], work):
                v.append(Violation("unknown-ref", md_path, r["line_start"], f"{r['ref']!r} is not a ref of "
                                                                            f"{work!r}"))
            if r["ref"] in seen:
                v.append(Violation("duplicate-ref", md_path, r["line_start"],
                                   f"{r['ref']!r} also at line {seen[r['ref']]}"))
            seen.setdefault(r["ref"], r["line_start"])
        # subtree ends recomputed from the file's own headings must equal the sidecar's line_end, and the
        # first node must open at line 1 and the root must close at the last line (exact tiling)
        if headings and len(headings) == len(rows):
            ends, stack = {}, []
            for k, (i, lv, _t) in enumerate(headings):
                while stack and headings[stack[-1]][1] >= lv:
                    ends[stack.pop()] = i - 1
                stack.append(k)
            for k in stack:
                ends[k] = nlines
            for k, r in enumerate(rows):
                if ends[k] != r["line_end"]:
                    v.append(Violation("tiling", md_path, r["line_start"], f"line_end {r['line_end']} but the "
                                                                           f"subtree ends at line {ends[k]}"))
        if rows and (rows[0]["line_start"] != 1 or rows[0]["line_end"] != nlines):
            v.append(Violation("tiling", md_path, 1, f"root covers {rows[0]['line_start']}..{rows[0]['line_end']}, "
                                                     f"file has {nlines} lines"))
        capped = without_amuds(rows)
        if len(capped) > sp.MAX_NODES:
            v.append(Violation("node-cap", md_path, 0, f"{len(capped)} nodes > {sp.MAX_NODES}"))
        elif not any(x.rule == "depth" for x in v):
            tokens = sidecar_outline_tokens(capped)
            if tokens > sp.MAX_OUTLINE_TOKENS:
                v.append(Violation("outline-cap", md_path, 0, f"outline {tokens} tokens > {sp.MAX_OUTLINE_TOKENS}"))
    elif len(headings) > sp.MAX_NODES:
        v.append(Violation("node-cap", md_path, 0, f"{len(headings)} nodes > {sp.MAX_NODES}"))

    # the pinned parser must see exactly the nodes the sidecar lists
    pn = parser_nodes(md_path)
    want = [(r["ref"], r["line_start"]) for r in rows] if rows is not None else [(h[2], h[0]) for h in headings]
    if len(pn) != len(want):
        v.append(Violation("parser-mismatch", md_path, 0, f"parser found {len(pn)} nodes, expected {len(want)}"))
    else:
        for (t, ln, _lv), (ref, ls) in zip(pn, want):
            if t != ref or ln != ls:
                v.append(Violation("parser-mismatch", md_path, ln, f"parser node {t!r}@{ln} != expected "
                                                                   f"{ref!r}@{ls}"))
                break
    return v


def validate_paths(paths) -> tuple:
    """(violations, files checked)."""
    allv, n = [], 0
    for p in paths:
        allv.extend(validate_file(p))
        n += 1
    return allv, n


def validate_list(works, out_dir) -> dict:
    """Coverage + validation over a work list. `works` = resolved work dicts."""
    from corpus.gen import read_scopes_json, work_slug
    out_dir = Path(out_dir)
    res = {"works": len(works), "scopes": 0, "failed": 0, "uncovered": 0, "violations": [], "uncovered_titles": []}
    for w in works:
        rec = read_scopes_json(out_dir, work_slug(w["title"]))
        if rec is None or not rec.get("scopes"):
            res["uncovered"] += 1
            res["uncovered_titles"].append(w["title"])
            continue
        for s in rec["scopes"]:
            res["scopes"] += 1
            p = out_dir / s["file"]
            if not p.exists():
                res["failed"] += 1
                res["violations"].append(Violation("sidecar-missing", p, 0, "scope file listed in scopes.json is "
                                                                              "missing"))
                continue
            vs = validate_file(p)
            if vs:
                res["failed"] += 1
                res["violations"].extend(vs)
    return res
