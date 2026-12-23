"""Work lists and the version rule.

Version rule (lead's decision, recorded in the snapshot MANIFEST too):
  * Hebrew/source-language text = exactly the version in the versions table (`gs_path`) when status is ok.
  * status no_source_version -> the Hebrew merged.json when it exists in the bucket (source "merged-fallback"),
    else none (source "none"). Same fallback when that gs_path no longer exists in the bucket
    (the list line keeps the table's versionTitle; the resolved record keeps `pinned_path`).
  * English = the English merged.json where it exists (source "merged"), else none.
Only the source-language version is pinned; English always comes from merged.json.

List line format: `title<TAB>versionTitle`; the versionTitle is the chosen Hebrew version, or the sentinel
`<merged>` (Hebrew merged.json fallback) or `<none>` (no Hebrew text). `grep -c .` counts works.

Core set rule (config/works.core.txt), by manifest category path:
  Tanakh/**, Mishnah/**, Talmud/Bavli/**, Halakhah/Mishneh Torah/**, Halakhah/Shulchan Arukh/**
  (each prefix includes that corpus' commentaries filed beneath it).
Stress set (config/works.stress.txt): Chullin; Kaf HaChayim on Shulchan Arukh, Orach Chayim; Likutei Halakhot;
  Arukh HaShulchan.
"""
import csv
import json
import os
from pathlib import Path

from corpus.bucket import BUCKET, DEFAULT_DATA, json_listing

REPO = Path(__file__).resolve().parents[1]
CONFIG = REPO / "config"
MANIFEST_PATH = Path(os.environ.get("SPI_MEMBERS_FILE") or REPO / "config" / "members.json")
VERSIONS_PATH = Path(os.environ.get("SPI_VERSIONS_FILE") or REPO / "config" / "versions.tsv")

CORE_PREFIXES = [
    ("Tanakh",),
    ("Mishnah",),
    ("Talmud", "Bavli"),
    ("Halakhah", "Mishneh Torah"),
    ("Halakhah", "Shulchan Arukh"),
]
STRESS = [
    "Chullin",
    "Kaf HaChayim on Shulchan Arukh, Orach Chayim",
    "Likutei Halakhot",
    "Arukh HaShulchan",
]
SENT_MERGED = "<merged>"
SENT_NONE = "<none>"
VERSION_RULE = (
    "hebrew: versions.tsv gs_path when status ok; no_source_version -> Hebrew merged.json if it exists "
    "(merged-fallback) else none; english: English merged.json where it exists (merged)"
)


def is_core(categories) -> bool:
    cats = tuple(categories)
    return any(cats[: len(p)] == p for p in CORE_PREFIXES)


def load_members(path=MANIFEST_PATH):
    """Distinct member dicts in manifest order (first occurrence wins)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    seen, out = set(), []
    for book in data["books"]:
        for m in book["members"]:
            if m["title"] in seen:
                continue
            seen.add(m["title"])
            out.append(m)
    return out


def load_versions(path=VERSIONS_PATH) -> dict:
    with open(path, encoding="utf-8", newline="") as f:
        return {r["work"]: r for r in csv.DictReader(f, delimiter="\t")}


def rel(gs_url: str) -> str:
    return gs_url[len(BUCKET):] if gs_url.startswith(BUCKET) else gs_url


def resolve_work(member: dict, ver: dict, listing: dict) -> dict:
    """Apply the version rule to one work. `listing` is {bucket-relative path: bytes}."""
    prefix = rel(member["gcs_prefix"])
    w = {"title": member["title"], "categories": member["categories"], "prefix": prefix,
         "core": is_core(member["categories"])}
    if ver and ver.get("status") == "ok" and ver.get("gs_path"):
        w["hebrew"] = {"versionTitle": ver["versionTitle"], "path": rel(ver["gs_path"]), "source": "pinned"}
        w["hebrew"]["exists"] = w["hebrew"]["path"] in listing
        if not w["hebrew"]["exists"]:
            # The pinned version was renamed/removed in this export: keep the choice recorded, use merged instead.
            w["hebrew"]["pinned_path"] = w["hebrew"]["path"]
            m = prefix + "Hebrew/merged.json"
            if m in listing:
                w["hebrew"].update(path=m, source="merged-fallback", exists=True)
            else:
                w["hebrew"].update(path=None, source="none", exists=False)
    else:
        p = prefix + "Hebrew/merged.json"
        if p in listing:
            w["hebrew"] = {"versionTitle": SENT_MERGED, "path": p, "source": "merged-fallback", "exists": True}
        else:
            w["hebrew"] = {"versionTitle": SENT_NONE, "path": None, "source": "none", "exists": False}
    p = prefix + "English/merged.json"
    w["english"] = ({"path": p, "source": "merged"} if p in listing
                    else {"path": None, "source": "none"})
    return w


def build_works(members, versions, listing):
    """All works, core first then the rest, each group in manifest order."""
    works = [resolve_work(m, versions.get(m["title"]), listing) for m in members]
    return [w for w in works if w["core"]] + [w for w in works if not w["core"]]


def line(w) -> str:
    return f"{w['title']}\t{w['hebrew']['versionTitle']}"


def lists_from_works(works):
    allw = works
    core = [w for w in works if w["core"]]
    by_title = {w["title"]: w for w in works}
    stress = [by_title[t] for t in STRESS]
    return {"all": allw, "core": core, "stress": stress}


def write_lists(works, config_dir=CONFIG):
    config_dir = Path(config_dir)
    config_dir.mkdir(parents=True, exist_ok=True)
    lists = lists_from_works(works)
    for name, ws in lists.items():
        (config_dir / f"works.{name}.txt").write_text("".join(line(w) + "\n" for w in ws), encoding="utf-8")
    (config_dir / "works.resolved.json").write_text(
        json.dumps({"version_rule": VERSION_RULE, "works": works}, ensure_ascii=False, indent=0) + "\n",
        encoding="utf-8")
    return lists


def read_list(name, config_dir=CONFIG):
    """[(title, versionTitle)] from config/works.<name>.txt."""
    out = []
    for ln in (Path(config_dir) / f"works.{name}.txt").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            t, _, v = ln.partition("\t")
            out.append((t, v))
    return out


def compare_versions(config_dir, versions: dict):
    """Differences between the lists' Hebrew version choices and a versions table.

    ok rows must match exactly; non-ok rows must not carry a version in the table (the list carries a sentinel).
    Returns a list of human-readable difference strings."""
    diffs = []
    for name in ("all", "core", "stress"):
        for title, vt in read_list(name, config_dir):
            row = versions.get(title)
            if row is None:
                diffs.append(f"{name}: {title}: not in versions table")
            elif row["status"] == "ok":
                if row["versionTitle"] != vt:
                    diffs.append(f"{name}: {title}: list {vt!r} != table {row['versionTitle']!r}")
            elif vt not in (SENT_MERGED, SENT_NONE):
                diffs.append(f"{name}: {title}: table has no source version but list has {vt!r}")
    return diffs


def run_select(compare=None, data_dir=DEFAULT_DATA, config_dir=CONFIG, refresh=False) -> int:
    members = load_members()
    versions = load_versions()
    listing = json_listing(data_dir, refresh)
    works = build_works(members, versions, listing)
    lists = write_lists(works, config_dir)
    src = {}
    for w in works:
        src[w["hebrew"]["source"]] = src.get(w["hebrew"]["source"], 0) + 1
    en = sum(1 for w in works if w["english"]["source"] == "merged")
    missing = [w["title"] for w in works if "pinned_path" in w["hebrew"]]
    print(f"works: all={len(lists['all'])} core={len(lists['core'])} stress={len(lists['stress'])}")
    print(f"hebrew source: {src}; english merged: {en}")
    if missing:
        print(f"WARNING: {len(missing)} pinned versions gone from this export (merged used or none), e.g. {missing[:3]}")
    print("now run: python scripts/main_text.py apply (the corrections of config/main-text.json)")
    if compare:
        diffs = compare_versions(config_dir, load_versions(compare))
        for d in diffs:
            print(d)
        print(f"version differences: {len(diffs)}")
        return 1 if diffs else 0
    return 0
