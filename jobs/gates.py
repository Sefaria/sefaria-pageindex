"""Row gates (code, no model): schema, word count, Hebrew terms, refs outside the node, refusal text."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from jobs import gates_he
from jobs.common import FAIL_SHARD_RATE, MAX_WORDS, hebrew_words, ledger_path

# a reply like this for a row is a refusal or an empty answer: that row never goes back to the same engine
REFUSALS = {"meta_text", "empty", "missing", "bad_json"}

META_RE = re.compile(
    r"\bI (?:cannot|can't|can not|am unable|am sorry|apologi[sz]e)\b|\bI'm (?:unable|sorry|not able)\b|"
    r"\bas an? (?:AI|language model)\b|\bunable to (?:summari[sz]e|comply|provide|access)\b|"
    r"\b(?:here is|here's) (?:the|a|your) (?:json|summary)\b|```", re.I)

_STOP = {"Chapter", "Chapters", "Verse", "Verses", "Section", "Sections", "Day", "Days", "Part", "Parts", "Book",
         "Page", "Pages", "Year", "Years", "Line", "Lines", "Item", "Number", "No", "Step", "Rule", "Law", "Laws",
         "Paragraph", "Footnote", "Note", "Century", "Figure", "Table"}
_NAME = r"[A-Z][A-Za-z'’\-]*"
REF_RE = re.compile(
    rf"\b((?:[1-4]\s)?{_NAME}(?:\s(?:of|on|the|de|ben|ibn|bar|b\.)\s{_NAME}|\s{_NAME}|\s(?:of|on)\s[a-z]+)*)"
    r"\s(\d+[ab]?(?::\d+[ab]?(?:[-–]\d+[ab]?)?)?(?:[-–]\d+[ab]?)?)\b")


def refs_in(summary: str) -> list[tuple[list[str], str]]:
    """(name words, locator) for each Sefaria-style ref in the text; "See Chapter 3" is not a ref."""
    out = []
    for m in REF_RE.finditer(summary):
        words = m.group(1).split()
        while words and words[0] in _STOP:
            words = words[1:]
        if not words or words[-1] in _STOP or (len(words) == 1 and re.fullmatch(r"[1-4]", words[0])):
            continue
        out.append((words, m.group(2)))
    return out


def ref_inside(found: str, node_ref: str) -> bool:
    base = re.split(r"[-–]", found)[0]
    return base == node_ref or any(base.startswith(node_ref + sep) for sep in (" ", ":", ","))


def _outside(words: list[str], loc: str, node_ref: str) -> bool:
    """Outside unless some trailing run of the name words ("Mentions Genesis" -> "Genesis") lands in the node."""
    return not any(ref_inside(" ".join(words[i:]) + " " + loc, node_ref) for i in range(len(words)))


def check_summary(summary, node_ref: str, node_words: set[str]) -> list[str]:
    """Reasons a summary fails the row gates (empty list = pass)."""
    if not isinstance(summary, str) or not summary.strip():
        return ["empty"]
    why = []
    if len(summary.split()) > MAX_WORDS:
        why.append("too_long")
    missing = hebrew_words(summary) - node_words
    if missing:
        why.append("hebrew_not_in_text")
    if any(_outside(w, loc, node_ref) for w, loc in refs_in(summary)):
        why.append("ref_outside_node")
    if META_RE.search(summary):
        why.append("meta_text")
    return why


def check_row(summary, ref: str, scope, lang: str = "en") -> list[str]:
    """The gates of the language the summary was written in, against its own node."""
    text = scope.text(ref, strip_headings=False)
    if lang == "he":
        return gates_he.check_summary(summary, f"{text}\n{scope.side[ref].get('he_ref') or ''}")
    return check_summary(summary, ref, hebrew_words(text))


def row_langs(out) -> dict:
    """{ref: language} an output records; a row without one was written in English."""
    rows = out.get("rows") if isinstance(out, dict) else None
    return {str(r.get("ref")).strip(): r.get("lang") or "en"
            for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)}


def schema_ok(out) -> bool:
    if not isinstance(out, dict) or not isinstance(out.get("rows"), list):
        return False
    return all(isinstance(r, dict) and isinstance(r.get("ref"), str) and isinstance(r.get("summary"), str)
               for r in out["rows"])


def check_shard(inp: dict, out, scope) -> dict:
    """{ok, schema, rows: {ref: [reasons]}, failed: n, total: n, rate}. `scope` supplies node text."""
    refs = [r["ref"] for r in inp["rows"]]
    total = len(refs)
    if not schema_ok(out):
        return {"ok": False, "schema": False, "rows": {r: ["schema"] for r in refs}, "failed": total, "total": total,
                "rate": 1.0}
    by_ref: dict[str, list] = {}
    for r in out["rows"]:
        by_ref.setdefault(r["ref"], []).append(r["summary"])
    rows, langs = {}, row_langs(out)
    for ref in refs:
        got = by_ref.get(ref, [])
        if len(got) != 1:
            rows[ref] = ["missing" if not got else "duplicate"]
            continue
        rows[ref] = check_row(got[0], ref, scope, langs[ref])
    extra = [r for r in by_ref if r not in set(refs)]
    failed = sum(1 for v in rows.values() if v) + len(extra)
    for e in extra:
        rows[e] = ["unknown_ref"]
    rate = failed / total if total else 1.0
    return {"ok": rate <= FAIL_SHARD_RATE, "schema": True, "rows": rows, "failed": failed, "total": total, "rate": rate}


def read_json(p: Path):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def shard_ids(scope_dir: Path) -> list[int]:
    return sorted(int(p.name.split(".")[0]) for p in Path(scope_dir).glob("*.in.json")
                  if p.name.split(".")[0].isdigit())


def state_path(scope_dir: Path, n: int) -> Path:
    """Per-shard row state (attempts, failed rows), written beside the input."""
    return Path(scope_dir) / f"{n}.state.json"


def read_state(scope_dir: Path, n: int) -> dict:
    d = read_json(state_path(scope_dir, n))
    return d if isinstance(d, dict) else {}


def failed_rows_path(fake: bool | None = None) -> Path:
    """The failed-rows list: one line per row given up on, with its reasons and engines."""
    env = os.environ.get("JOBS_FAILED_ROWS")
    if env:
        return Path(env)
    led = ledger_path(fake)
    return led.with_name("failed-rows.fake.jsonl" if "fake" in led.name else "failed-rows.jsonl")


def reply_summaries(out) -> dict[str, list]:
    """{ref or row id: [summaries]} of the well-formed entries of an output or a reply."""
    by: dict[str, list] = {}
    rows = out.get("rows") if isinstance(out, dict) else None
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and isinstance(r.get("summary"), str) and isinstance(r.get("ref"), (str, int)):
            by.setdefault(str(r["ref"]).strip(), []).append(r["summary"])
    return by


def reply_rejection(out, sent: set[str]) -> str | None:
    """Why a reply's ids reject it whole, or None. An unsent or a repeated id means the model mislabelled rows, so no
    id in the reply can be trusted. A missing id is not a rejection: that row alone is asked again."""
    rows = out.get("rows") if isinstance(out, dict) else None
    ids = [str(r.get("ref")).strip() for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    if set(ids) - sent:
        return "unknown_id"
    return "duplicate_id" if len(ids) != len(set(ids)) else None


def row_problems(got: list, ref: str, scope, lang: str = "en") -> list[str]:
    """Row gates for one row against its own node only; `got` is what the reply holds for it."""
    if len(got) != 1:
        return ["missing" if not got else "duplicate"]
    return check_row(got[0], ref, scope, lang)


def row_state(scope, scope_dir: Path, n: int, inp: dict | None = None):
    """(accepted {ref: summary}, failed {ref: reasons}, pending [refs]) of one shard. Every row is judged on its own."""
    inp = inp or read_json(Path(scope_dir) / f"{n}.in.json")
    if inp is None:
        return {}, {}, []
    out = read_json(Path(scope_dir) / f"{n}.out.json")
    by, langs = reply_summaries(out), row_langs(out)
    state = read_state(scope_dir, n)
    accepted, failed, pending = {}, {}, []
    for r in inp["rows"]:
        ref = r["ref"]
        if by.get(ref) and not row_problems(by[ref], ref, scope, langs.get(ref, "en")):
            accepted[ref] = by[ref][0]
        elif state.get(ref, {}).get("failed"):
            failed[ref] = state[ref].get("why") or []
        else:
            pending.append(ref)
    return accepted, failed, pending


def shard_status(scope_dir: Path, n: int, scope):
    """('missing'|'failed'|'passed', check-result or None). A shard whose rows are all accepted or on the failed-rows
    list is settled and counts as passed; so does an older output within the 5% rule."""
    inp = read_json(Path(scope_dir) / f"{n}.in.json")
    out_p = Path(scope_dir) / f"{n}.out.json"
    if inp is None:
        return "missing", None
    state = read_state(scope_dir, n)
    all_failed = bool(inp["rows"]) and all(state.get(r["ref"], {}).get("failed") for r in inp["rows"])
    if not out_p.exists() and not all_failed:
        return "missing", None
    res = check_shard(inp, read_json(out_p) or {"rows": []}, scope)
    if res["ok"] or not row_state(scope, scope_dir, n, inp)[2]:
        return "passed", res
    return "failed", res


def accepted_state(scope, scope_dir: Path, states: dict | None = None):
    """(accepted {ref: summary}, resolved set). Resolved is accepted or on the failed-rows list: neither blocks a
    parent; a row that is still to be asked does. `states` receives each shard's row_state, so it is gated once."""
    accepted, resolved = {}, set()
    for n in shard_ids(scope_dir):
        acc, failed, pending = row_state(scope, scope_dir, n)
        if states is not None:
            states[n] = (acc, failed, pending)
        accepted.update(acc)
        resolved.update(acc)
        resolved.update(failed)
    return accepted, resolved
