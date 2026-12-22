"""Coverage audit of the whole library (Step 23).

Reads only. It checks the hand-offs (work list -> cards -> scope records -> markdown, sidecar and tree files),
explains every work that has no text and every title in the snapshot's table of contents that is not in the
work list, and writes config/no-text.json and reports/coverage.md. It never touches anything under data/
except reading it, never adds works, and makes no network call (the export listing comes from the cache).

Final line (grep target): coverage: works W scopes S missing files: M unexplained empty: E unexplained absent: A
partial: P missing levels: L

A level is missing when the work's schema names it above the leaf (sectionNames) and some leaf of the primary layout
has no node for its section at that level. config/level-exceptions.json documents accepted ones, with the reason.
--levels <file> also writes the audit (missing levels and sections with many direct passages) as JSON.
"""
import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from corpus.bucket import DEFAULT_DATA, json_listing  # noqa: E402
from spi import paths  # noqa: E402

CONFIG = REPO / "config"
REPORTS = REPO / "reports"
SNAPSHOT = Path(os.environ.get("SPI_SNAPSHOT_DIR", DEFAULT_DATA / "snapshot"))
EXPORT_PREFIX = "json/"

# Facts recorded by hand on 2026-12-21 when a source file was opened (the script cannot download it).
# Each one is also checked by the script against the export listing before it is used.
OPENED_BY_HAND = {
    "Ma'amar Tzipita LeYeshuah": (
        "2026-12-21: json/Musar/Acharonim/Ma'amar Tzipita LeYeshuah/Hebrew/merged.json downloaded from the public "
        "bucket and opened: categories [Musar, Acharonim], 80 non-empty Hebrew text strings."
    ),
}


def load_works(config_dir=CONFIG):
    """(works.all.txt rows, resolved works) as read from config."""
    rows = []
    for ln in (Path(config_dir) / "works.all.txt").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            title, _, version = ln.partition("\t")
            rows.append((title, version))
    resolved = json.loads((Path(config_dir) / "works.resolved.json").read_text(encoding="utf-8"))["works"]
    return rows, resolved


def has_text(work) -> bool:
    return work["hebrew"].get("source") != "none" or work["english"].get("source") != "none"


class ListingIndex:
    """Export listing {bucket-relative path: bytes} with lookups by prefix and by path segment."""

    def __init__(self, listing):
        self.paths = sorted(p for p in listing if p.startswith(EXPORT_PREFIX))
        self.by_segment = defaultdict(list)
        for p in self.paths:
            for seg in set(p.split("/")):
                self.by_segment[seg].append(p)

    def under(self, prefix):
        return [p for p in self.paths if p.startswith(prefix)]

    def with_segment(self, name):
        return self.by_segment.get(name, [])


def toc_nodes(toc):
    """{title: node} for every table-of-contents node that carries a title and categories (first wins)."""
    found = {}

    def walk(n):
        if isinstance(n, dict):
            if "title" in n and "categories" in n:
                found.setdefault(n["title"], n)
            for c in n.get("contents") or []:
                walk(c)
        elif isinstance(n, list):
            for c in n:
                walk(c)

    walk(toc)
    return found


def classify_empty(work, index: ListingIndex):
    """Reason for a work with no text in the resolved list. Returns an entry dict."""
    title = work["title"]
    under_prefix = index.under(work["prefix"])
    elsewhere = [p for p in index.with_segment(title) if not p.startswith(work["prefix"])]
    entry = {"title": title, "categories": work["categories"], "prefix": work["prefix"], "kind": "empty"}
    if under_prefix:
        entry.update(reason="generator fault: export has files under the work's prefix but none was resolved",
                     fault=True, evidence=under_prefix[:4], text_we_could_add=True)
    elif elsewhere:
        entry.update(reason="generator fault: the export holds the title under another category path",
                     fault=True, evidence=elsewhere[:6], text_we_could_add=True)
        if title in OPENED_BY_HAND:
            entry["opened_source"] = OPENED_BY_HAND[title]
    else:
        entry.update(reason="export has no version: no file under the prefix and no path names the title",
                     fault=False, evidence=[f"listing objects searched: {len(index.paths)}",
                                            f"paths under prefix: 0", f"paths naming the title: 0"],
                     text_we_could_add=False)
    return entry


def classify_absent(title, node, index: ListingIndex, snapshot_hits):
    """Reason for a table-of-contents title that is not in the work list."""
    export_hits = [p for p in index.with_segment(title)]
    entry = {"title": title, "categories": node.get("categories"), "kind": "absent",
             "is_collection": bool(node.get("isCollection")),
             "export_paths": len(export_hits), "snapshot_paths": len(snapshot_hits),
             "evidence": export_hits[:3] or snapshot_hits[:3]
             or [f"export paths naming the title: 0", f"snapshot paths naming the title: 0"]}
    if export_hits:
        entry.update(reason="not in works.all.txt; text exists in the export", text_we_could_add=True)
    elif node.get("isCollection"):
        entry.update(reason="table-of-contents collection node; no text of its own in the export",
                     text_we_could_add=False)
    else:
        entry.update(reason="not in works.all.txt; no text in the export", text_we_could_add=False)
    return entry


def snapshot_index(snapshot_dir=SNAPSHOT):
    """{path segment: [snapshot relative paths]} for the chosen-version JSON copies."""
    idx = defaultdict(list)
    root = Path(snapshot_dir) / "json"
    if not root.exists():
        return idx
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            rel = os.path.relpath(os.path.join(dirpath, f), snapshot_dir)
            for seg in set(rel.split("/")):
                idx[seg].append(rel)
    return idx


def scope_checks(data_dir, works, resolved_empty_titles):
    """Counts and missing-file check for the scope hand-off. Reads sizes and names, never the markdown."""
    data_dir = Path(data_dir)
    scopes_dir = data_dir / "scopes"
    counts = {"works": len(works), "work_cards": 0, "sub_scope_cards": 0, "scope_records": 0,
              "markdown": 0, "sidecar": 0, "tree": 0, "missing": 0, "stub_works": 0,
              "stub_mismatch": []}
    with open(data_dir / "cards.jsonl", encoding="utf-8") as f:
        for ln in f:
            if not ln.strip():
                continue
            level = json.loads(ln).get("level")
            if level == "work":
                counts["work_cards"] += 1
            elif level == "sub-scope":
                counts["sub_scope_cards"] += 1
    for w in works:
        rec_path = scopes_dir / f"{work_slug(w['title'])}.scopes.json"
        if not rec_path.exists():
            counts["missing"] += 1
            continue
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        stub = bool(rec.get("stub"))
        counts["stub_works"] += stub
        if stub != (w["title"] in resolved_empty_titles):
            counts["stub_mismatch"].append(w["title"])
        for sc in rec.get("scopes", []):
            counts["scope_records"] += 1
            for key, name in (("markdown", sc["file"]), ("sidecar", sc["sidecar"]),
                              ("tree", sc["slug"] + ".tree.json")):
                if (scopes_dir / name).exists():
                    counts[key] += 1
                else:
                    counts["missing"] += 1
    counts["markdown_files"] = sum(1 for p in scopes_dir.glob("*.md"))
    counts["sidecar_files"] = sum(1 for p in scopes_dir.glob("*.sidecar.jsonl"))
    counts["tree_files"] = sum(1 for p in scopes_dir.glob("*.tree.json"))
    return counts


def work_slug(title: str) -> str:
    from corpus.gen import work_slug as _ws
    return _ws(title)


def partial_works(data_dir, works, expected) -> tuple:
    """(partial works, documented works): a work is partial when a language holds fewer segments than the build
    must (config/gaps.json: the chosen version plus what merged fills), beyond the documented reasons."""
    from scripts.gaps import held_counts
    from corpus.gen import read_scopes_json
    partial, documented = [], 0
    scopes_dir = Path(data_dir) / "scopes"
    for w in works:
        entry = expected.get(w["title"])
        if entry is None:
            partial.append({"title": w["title"], "missing": "not measured"})
            continue
        documented += any("documented" in d for d in entry.values())
        if not entry:
            continue
        rec = read_scopes_json(scopes_dir, work_slug(w["title"]))
        held = held_counts(rec, scopes_dir) if rec else {"hebrew": 0, "english": 0}
        short = {side: d["expect"] - d.get("documented", {}).get("not-in-schema", 0) - held[side]
                 for side, d in entry.items()}
        short = {k: v for k, v in short.items() if v > 0}
        if short:
            partial.append({"title": w["title"], "missing": short})
    return partial, documented


WIDE_SECTION = 150
_ADDRESS = re.compile(r"\d+[ab]?(?::\d+[ab]?)*")


def schema_levels(schema: dict) -> dict:
    """{ref of a numbered array of the schema: its sectionNames}, the refs named as corpus.gen names them."""
    from corpus.gen import node_titles
    out = {}

    def walk(node, ref):
        nodes = node.get("nodes")
        if nodes:
            for child in nodes:
                walk(child, ref if child.get("default") else f"{ref}, {node_titles(child)[0]}".strip())
        if node.get("nodeType") == "JaggedArrayNode":
            depth = node.get("depth") or 1
            names = node.get("sectionNames") or node.get("addressTypes") or []
            out[ref] = list(names) + ["?"] * (depth - len(names))

    walk(schema.get("schema") or {}, schema.get("title", ""))
    return out


def primary_scopes(rec: dict) -> list:
    """The scopes that hold the work's text once: the default layout, else by-perek."""
    for layout in ("default", "by-perek"):
        chosen = [s for s in rec.get("scopes", []) if s.get("layout", "default") == layout]
        if chosen:
            return chosen
    return rec.get("scopes", [])


def work_levels(scopes_dir: Path, rec: dict, levels: dict) -> tuple:
    """({level name: (sections without a node, one example)}, [(node ref, direct passages)]) of one work."""
    missing, wide = defaultdict(set), []
    for sc in primary_scopes(rec):
        stack, direct = [], defaultdict(int)          # open ancestors: (level, ref)
        with open(scopes_dir / sc["sidecar"], encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                while stack and stack[-1][0] >= row["level"]:
                    stack.pop()
                if row["leaf"]:
                    if stack:
                        direct[stack[-1][1]] += 1
                    base, _, at = row["ref"].rpartition(" ")
                    if base in levels and _ADDRESS.fullmatch(at):
                        parts = at.split(":")
                        refs = [r for _, r in stack]
                        for k in range(1, len(parts)):
                            section = f"{base} {':'.join(parts[:k])}"
                            # a node of the section, or one of an exact range inside it ("Shabbat 20b:1-4")
                            if not any(r == section or (r.startswith(section + ":") and "-" in r[len(section):])
                                       for r in refs):
                                name = levels[base][k - 1] if k <= len(levels[base]) else "?"
                                missing[name].add(section)
                stack.append((row["level"], row["ref"]))
        wide += [(ref, n) for ref, n in direct.items() if n > WIDE_SECTION]
    return {k: (len(v), min(v)) for k, v in missing.items()}, wide


def level_checks(data_dir, works, exceptions, snapshot=SNAPSHOT) -> dict:
    """The level audit of every work: undocumented and documented missing levels, and wide sections."""
    from corpus import fill as fl
    from corpus.gen import read_scopes_json, schema_filename
    scopes_dir = Path(data_dir) / "scopes"
    out = {"missing": [], "documented": [], "wide": [], "unread": []}
    for w in works:
        if not has_text(w):
            continue
        rel = schema_filename(w["title"])
        path = Path(snapshot) / rel
        path = path if path.exists() else fl.cache_dir() / rel
        rec = read_scopes_json(scopes_dir, work_slug(w["title"]))
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out["unread"].append(w["title"])
            continue
        if rec is None:                          # counted as a missing file
            continue
        missing, wide = work_levels(scopes_dir, rec, schema_levels(schema))
        for level, (n, example) in sorted(missing.items()):
            reason = exceptions.get(w["title"], {}).get(level)
            entry = {"work": w["title"], "level": level, "sections": n, "example": example}
            out["documented" if reason else "missing"].append(dict(entry, reason=reason) if reason else entry)
        out["wide"] += [{"work": w["title"], "node": ref, "passages": n} for ref, n in wide]
    return out


def level_exceptions(config_dir=CONFIG) -> dict:
    """{work title: {level name: reason}} from config/level-exceptions.json."""
    p = Path(config_dir) / "level-exceptions.json"
    return json.loads(p.read_text(encoding="utf-8"))["works"] if p.exists() else {}


def run(data_dir, write=True):
    rows, resolved = load_works()
    listing = json_listing(DEFAULT_DATA)
    index = ListingIndex(listing)
    toc = json.loads((SNAPSHOT / "table_of_contents.json").read_text(encoding="utf-8"))
    nodes = toc_nodes(toc)
    snap = snapshot_index(SNAPSHOT)

    empty_works = [w for w in resolved if not has_text(w)]
    empty_titles = {w["title"] for w in empty_works}
    empty = [classify_empty(w, index) for w in empty_works]
    listed = {w["title"] for w in resolved}
    absent_titles = sorted(t for t in nodes if t not in listed)
    absent = [classify_absent(t, nodes[t], index, snap.get(t, [])) for t in absent_titles]
    unlisted_in_work_list = sorted(t for t in listed if t not in nodes)

    checks = scope_checks(data_dir, resolved, empty_titles)
    unexplained_empty = sum(1 for e in empty if not e.get("reason")) + len(checks["stub_mismatch"])
    unexplained_absent = sum(1 for a in absent if not a.get("reason") or not a.get("evidence"))
    count_problems = []
    if len(rows) != len(resolved):
        count_problems.append(f"work list {len(rows)} != resolved {len(resolved)}")
    if checks["work_cards"] != len(resolved):
        count_problems.append(f"work cards {checks['work_cards']} != works {len(resolved)}")
    if checks["scope_records"] != checks["sub_scope_cards"]:
        count_problems.append(f"scope records {checks['scope_records']} != sub-scope cards {checks['sub_scope_cards']}")
    for k in ("markdown_files", "sidecar_files", "tree_files"):
        if checks[k] != checks["scope_records"]:
            count_problems.append(f"{k} {checks[k]} != scope records {checks['scope_records']}")

    summary = {
        "works": len(resolved), "scopes": checks["scope_records"], "missing_files": checks["missing"],
        "empty_works": len(empty), "empty_faults": sum(1 for e in empty if e.get("fault")),
        "empty_could_add": sum(1 for e in empty if e.get("text_we_could_add")),
        "absent_titles": len(absent), "absent_with_text": sum(1 for a in absent if a["export_paths"]),
        "work_without_toc": unlisted_in_work_list, "count_problems": count_problems,
        "unexplained_empty": unexplained_empty, "unexplained_absent": unexplained_absent,
        "stub_mismatch": checks["stub_mismatch"], "checks": checks,
    }
    gaps = CONFIG / "gaps.json"
    expected = json.loads(gaps.read_text(encoding="utf-8"))["works"] if gaps.exists() else {}
    summary["partial"], summary["documented_gaps"] = partial_works(data_dir, resolved, expected)
    summary["levels"] = level_checks(data_dir, resolved, level_exceptions())
    if write:
        no_text = {
            "generated_by": "scripts/coverage.py", "listing": "cache/json-listing.txt (export 2026-11-01)",
            "listing_objects": len(listing), "empty": empty, "absent": absent,
            "work_without_toc_entry": unlisted_in_work_list,
        }
        (CONFIG / "no-text.json").write_text(json.dumps(no_text, ensure_ascii=False, indent=1) + "\n",
                                             encoding="utf-8")
        write_report(summary, empty, absent)
    return summary


def write_report(s, empty, absent):
    REPORTS.mkdir(parents=True, exist_ok=True)
    c = s["checks"]
    lines = ["# Coverage audit (Step 23)", "",
             "Generated by `scripts/coverage.py`. Export listing: 2026-11-01 cache.", "",
             "## Hand-off counts", "", "| hand-off | count |", "|---|---|",
             f"| works (resolved) | {s['works']} |", f"| work cards | {c['work_cards']} |",
             f"| scope records | {s['scopes']} |", f"| sub-scope cards | {c['sub_scope_cards']} |",
             f"| markdown | {c['markdown_files']} |", f"| sidecar | {c['sidecar_files']} |",
             f"| tree | {c['tree_files']} |", f"| missing files | {s['missing_files']} |", "",
             f"Count problems: {s['count_problems'] or 'none'}", "",
             f"## Works with no text: {len(empty)}", "",
             f"Generator faults (text exists, not resolved): {s['empty_faults']}. Could be added: {s['empty_could_add']}.", ""]
    for e in empty:
        lines.append(f"- {e['title']} ({'/'.join(e['categories'])}): {e['reason']}")
        if e.get("opened_source"):
            lines.append(f"  - {e['opened_source']}")
    lines += ["", f"## Table-of-contents titles not in the work list: {len(absent)}", "",
              f"With text in the export: {s['absent_with_text']}.", ""]
    for a in absent:
        lines.append(f"- {a['title']} ({'/'.join(a['categories'] or [])}): {a['reason']} "
                     f"[export files {a['export_paths']}, snapshot files {a['snapshot_paths']}]")
    lines += ["", f"Work in the list without a table-of-contents entry: {s['work_without_toc'] or 'none'}", ""]
    lines += [f"## Partial works (segments missing without a documented reason): {len(s['partial'])}", "",
              f"Works with a documented gap (config/gaps.json): {s['documented_gaps']}.", ""]
    lines += [f"- {p['title']}: {p['missing']}" for p in s["partial"]]
    lines.append("")
    (REPORTS / "coverage.md").write_text("\n".join(lines), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-write", action="store_true", help="print the summary without writing config or reports")
    ap.add_argument("--data-dir", default=str(paths.DATA_DIR))
    ap.add_argument("--levels", help="also write the level audit to this JSON file")
    args = ap.parse_args(argv)
    s = run(args.data_dir, write=not args.no_write)
    if args.levels:
        Path(args.levels).write_text(json.dumps(s["levels"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for e in s["levels"]["missing"][:10]:
        print(f"missing level: {e['work']}: {e['level']} ({e['sections']} sections, e.g. {e['example']})")
    for t in s["levels"]["unread"][:10]:
        print(f"schema not read: {t}")
    print(f"works {s['works']}, scopes {s['scopes']}, empty works {s['empty_works']} "
          f"(generator faults {s['empty_faults']}, could add {s['empty_could_add']}), "
          f"absent titles {s['absent_titles']} (with text {s['absent_with_text']})")
    for p in s["count_problems"]:
        print(f"count problem: {p}")
    for t in s["stub_mismatch"][:10]:
        print(f"stub mismatch: {t}")
    print(f"coverage: works {s['works']} scopes {s['scopes']} missing files: {s['missing_files']} "
          f"unexplained empty: {s['unexplained_empty']} unexplained absent: {s['unexplained_absent']} "
          f"partial: {len(s['partial'])} missing levels: {len(s['levels']['missing'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
