"""Text gaps: the segments we hold against the export's merged version, per work and language.

  listing   list the public export over HTTPS (name, size, md5) into cache/gaps/export-listing.json
  fetch     download the merged files that can differ from what the snapshot holds into cache/merged/
  measure   per work and language: merged segments, chosen segments, fillable, refused; writes measure.jsonl
  config    add the addable works to the work list and pin config/fills.json from measure.jsonl

Downloads go to the cache only; the pinned snapshot is never written.
"""
import argparse
import base64
import hashlib
import json
import multiprocessing as mp
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from corpus import fill as fl  # noqa: E402
from corpus import gen  # noqa: E402
from corpus import select as sel  # noqa: E402
from corpus.bucket import DEFAULT_DATA, HTTPS  # noqa: E402
from corpus.snapshot import DEFAULT_DEST, fetch  # noqa: E402

CACHE = DEFAULT_DATA / "cache" / "gaps"
LISTING = CACHE / "export-listing.json"
MEASURE = CACHE / "measure.jsonl"
API = "https://storage.googleapis.com/storage/v1/b/sefaria-export/o"
LANGS = (("hebrew", "Hebrew"), ("english", "English"))


def list_export() -> dict:
    out, token = {}, None
    while True:
        q = {"prefix": "json/", "fields": "items(name,size,md5Hash),nextPageToken", "maxResults": "5000"}
        if token:
            q["pageToken"] = token
        with urllib.request.urlopen(API + "?" + urllib.parse.urlencode(q), timeout=120) as r:
            d = json.load(r)
        for it in d.get("items", []):
            out[it["name"]] = [int(it["size"]), it.get("md5Hash", "")]
        token = d.get("nextPageToken")
        if not token:
            return out


def read_listing() -> dict:
    return json.loads(LISTING.read_text(encoding="utf-8"))


def works_resolved() -> list:
    return json.loads((sel.CONFIG / "works.resolved.json").read_text(encoding="utf-8"))["works"]


_moved = {}


def moved_prefixes(listing) -> dict:
    """{title: the one export prefix that holds its merged files}; a later export moves works between categories."""
    if id(listing) not in _moved:
        found = {}
        for p in listing:
            parts = p.split("/")
            if parts[-1] == "merged.json" and parts[-2] in ("Hebrew", "English"):
                found.setdefault(parts[-3], set()).add("/".join(parts[:-2]) + "/")
        _moved[id(listing)] = {t: next(iter(v)) for t, v in found.items() if len(v) == 1}
    return _moved[id(listing)]


def merged_path(work, folder, listing):
    prefix = work["prefix"]
    if not any(f"{prefix}{f}/merged.json" in listing for _s, f in LANGS):
        prefix = moved_prefixes(listing).get(work["title"], prefix)
    p = f"{prefix}{folder}/merged.json"
    return p if p in listing else None


def md5_b64(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return base64.b64encode(h.digest()).decode()


def same_in_snapshot(rel, listing) -> bool:
    f = DEFAULT_DEST / rel
    size, md5 = listing[rel]
    return f.exists() and f.stat().st_size == size and md5_b64(f) == md5


def wanted(works, listing) -> dict:
    """{relpath: size} of the merged files the measurement reads that the snapshot does not already hold."""
    out = {}
    for w in works:
        for _side, folder in LANGS:
            p = merged_path(w, folder, listing)
            if p and not same_in_snapshot(p, listing):
                out[p] = listing[p][0]
    return out


def download(need: dict, listing: dict, workers=3) -> dict:
    cache = fl.cache_dir()
    todo = {p: s for p, s in need.items()
            if not ((cache / p).exists() and (cache / p).stat().st_size == s and md5_b64(cache / p) == listing[p][1])}
    failed = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (p, err) in enumerate(ex.map(lambda it: fetch(it[0], cache, it[1]), list(todo.items())), 1):
            if err:
                failed[p] = err
            if i % 500 == 0:
                print(f"  {i}/{len(todo)}", flush=True)
    print(f"needed {len(need)}, downloaded {len(todo) - len(failed)}, failed {len(failed)}")
    return failed


def _text(path: Path):
    return json.loads(path.read_bytes()).get("text")


def held_counts(rec, scopes_dir) -> dict:
    """Segments with Hebrew / English in the generated scopes that make up the work once."""
    from index.scopes import _default_scopes
    he = en = 0
    for s in _default_scopes(rec):
        if s.get("layout", "default") not in ("default", "by-perek"):
            continue
        with open(Path(scopes_dir) / s["sidecar"], encoding="utf-8") as f:
            for ln in f:
                if '"leaf": true' in ln:
                    r = json.loads(ln)
                    he += r["he_chars"] > 0
                    en += r["en_chars"] > 0
    return {"hebrew": he, "english": en}


def measure_work(args) -> dict:
    work, listing_entry = args
    out = {"title": work["title"], "categories": work["categories"], "langs": {}}
    rec = gen.read_scopes_json(gen.DEFAULT_OUT, gen.work_slug(work["title"]))
    held = held_counts(rec, gen.DEFAULT_OUT) if rec else {"hebrew": 0, "english": 0}
    for side, _folder in LANGS:
        src = work[side]["path"] if work[side].get("exists", True) else None
        rel, md5 = listing_entry[side]
        chosen = _text(gen.input_file(DEFAULT_DEST, src)) if src else None
        d = {"held": held[side], "chosen": len(fl.flat(chosen, gen.clean_text)), "merged": 0, "added": 0,
             "mismatch": 0, "duplicate": 0}
        if rel:
            f = fl.cache_dir() / rel
            if not f.exists():
                f = DEFAULT_DEST / rel
            merged = _text(f)
            d["merged"] = len(fl.flat(merged, gen.clean_text))
            _, stats, _, refused = fl.fill(chosen, merged, gen.clean_text)
            d.update(stats)
            if stats["added"]:
                d["path"], d["sha256"] = rel, hashlib.sha256(f.read_bytes()).hexdigest()
            if refused:
                d["refused_sample"] = [[list(p), why] for p, why in refused[:3]]
        out["langs"][side] = d
    return out


def measure(works, listing, procs=3) -> list:
    jobs = []
    for w in works:
        if w["hebrew"].get("lang"):      # its main text is not Hebrew: Sefaria's merged Hebrew is no measure of it
            continue
        entry = {}
        for side, folder in LANGS:
            p = merged_path(w, folder, listing)
            entry[side] = (p, listing[p][1] if p else "")
        jobs.append((w, entry))
    rows = []
    with mp.Pool(procs, maxtasksperchild=50) as pool:
        for i, r in enumerate(pool.imap(measure_work, jobs, chunksize=4), 1):
            rows.append(r)
            if i % 500 == 0:
                print(f"  {i}/{len(jobs)}", flush=True)
    return rows


def totals(rows) -> dict:
    out = {}
    for side, _ in LANGS:
        ds = [r["langs"][side] for r in rows]
        out[side] = {"works_incomplete": sum(1 for d in ds if d["added"] + d["mismatch"] + d["duplicate"]),
                     "works_fillable": sum(1 for d in ds if d["added"]),
                     **{k: sum(d[k] for d in ds) for k in ("merged", "chosen", "held", "added", "mismatch",
                                                           "duplicate")}}
    return out


def read_measure() -> list:
    return [json.loads(l) for l in MEASURE.read_text(encoding="utf-8").splitlines() if l.strip()]


# ------------------------------------------------------------------ work list and fills

def addable(no_text: dict) -> list:
    """(title, categories, export prefix) of the works whose text exists and is not in the build."""
    out = []
    for e in no_text["absent"] + no_text["empty"]:
        if not e.get("text_we_could_add"):
            continue
        hits = [p for p in e["evidence"] if p.endswith("/merged.json")]
        if not hits:
            raise SystemExit(f"{e['title']}: no merged.json in the audit evidence")
        out.append((e["title"], e["categories"], hits[0].rsplit("/", 2)[0] + "/"))
    return out


def resolve_added(title, categories, prefix, listing) -> dict:
    w = {"title": title, "categories": categories, "prefix": prefix, "core": sel.is_core(categories)}
    p = prefix + "Hebrew/merged.json"
    w["hebrew"] = ({"versionTitle": sel.SENT_MERGED, "path": p, "source": "merged-fallback", "exists": True}
                   if p in listing else {"versionTitle": sel.SENT_NONE, "path": None, "source": "none",
                                         "exists": False})
    p = prefix + "English/merged.json"
    w["english"] = ({"path": p, "source": "merged"} if p in listing else {"path": None, "source": "none"})
    return w


def added_list() -> list:
    """config/added-works.json, derived once from the coverage audit (which forgets them after they are added)."""
    path = sel.CONFIG / "added-works.json"
    if not path.exists():
        no_text = json.loads((sel.CONFIG / "no-text.json").read_text(encoding="utf-8"))
        path.write_text(json.dumps(addable(no_text), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


def add_works(listing) -> list:
    """Add (or repair) the addable works in works.all.txt / works.core.txt / works.resolved.json; returns them."""
    doc = json.loads((sel.CONFIG / "works.resolved.json").read_text(encoding="utf-8"))
    by = {w["title"]: i for i, w in enumerate(doc["works"])}
    added = []
    for title, cats, prefix in added_list():
        w = resolve_added(title, cats, prefix, listing)
        if title in by:
            doc["works"][by[title]] = w
        else:
            doc["works"].append(w)
        added.append(w)
    (sel.CONFIG / "works.resolved.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    for name in ("all", "core"):
        path = sel.CONFIG / f"works.{name}.txt"
        lines = path.read_text(encoding="utf-8").splitlines()
        at = {ln.partition("\t")[0]: i for i, ln in enumerate(lines)}
        for w in added:
            if w["title"] in at:
                lines[at[w["title"]]] = sel.line(w)
            elif name == "all" or w["core"]:
                lines.append(sel.line(w))
        path.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    return added


def pin(listing, last_export) -> dict:
    """config/fills.json from measure.jsonl plus the sha256 of the inputs of added works."""
    cfg = {"export": last_export, "works": {}, "files": {}}
    for r in read_measure():
        langs = {s: {"path": d["path"], "sha256": d["sha256"]} for s, d in r["langs"].items() if d["added"]}
        if langs:
            cfg["works"][r["title"]] = langs
    by = {w["title"]: w for w in works_resolved()}
    for title, _c, _p in added_list():
        w = by[title]
        for rel in (w["hebrew"]["path"], w["english"]["path"], gen.schema_filename(title)):
            if rel and not (DEFAULT_DEST / rel).exists():
                cfg["files"][rel] = hashlib.sha256((fl.cache_dir() / rel).read_bytes()).hexdigest()
        # an added work reads its merged files directly: nothing to fill
        cfg["works"].pop(title, None)
    fl.FILLS_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=0, sort_keys=True) + "\n",
                             encoding="utf-8")
    return cfg


def expectations(stage_report) -> dict:
    """config/gaps.json: per work the segments the build must hold (chosen + filled), and each documented gap."""
    staged = {r["title"]: r for r in (json.loads(l) for l in Path(stage_report).read_text("utf-8").splitlines())}
    measured = {r["title"]: r for r in read_measure()}
    path = sel.CONFIG / "gaps.json"
    old = json.loads(path.read_text(encoding="utf-8"))["works"] if path.exists() else {}
    rules = sel.CONFIG / "main-text.json"
    corrected = json.loads(rules.read_text(encoding="utf-8"))["works"] if rules.exists() else {}
    works = {}
    for w in works_resolved():
        t, st, m = w["title"], staged.get(w["title"]), measured.get(w["title"])
        if t in corrected or m is None and w["hebrew"].get("lang"):
            # merged is no measure of these: what the generator was given, else what the last build held; a work with
            # neither is left out, and the coverage audit then reports it as not measured
            if st:
                works[t] = {side: {"expect": n, **({"documented": {"not-in-schema": n - st["written"][side]}}
                                                   if n > st["written"][side] else {})}
                            for side, n in st["given"].items() if n}
            elif t in old:
                works[t] = old[t]
            continue
        entry = {}
        for side, _ in LANGS:
            d = m["langs"][side] if m else None
            # an added or repaired work is read straight from merged: what the generator was given
            direct = st and (d is None or d["merged"] == 0 and st["given"][side])
            expect = st["given"][side] if direct else d["chosen"] + d["added"]
            why = {}
            if d and not direct:
                if d["duplicate"]:
                    why["duplicate"] = d["duplicate"]
                if d["mismatch"]:
                    why["mismatch"] = d["mismatch"]
            if st and st["given"][side] > st["written"][side]:
                why["not-in-schema"] = st["given"][side] - st["written"][side]
            if expect or why:
                entry[side] = {"expect": expect, **({"documented": why} if why else {})}
        works[t] = entry
    out = {"export": (CACHE / "last_export.txt").read_text(encoding="utf-8").strip(),
           "reasons": {"duplicate": "merged holds the passage under another index; the chosen version already has it",
                       "mismatch": "merged splits the text differently from the chosen version (string against list)",
                       "not-in-schema": "export text under a key the work's schema does not have (an older copy)"},
           "works": works}
    (sel.CONFIG / "gaps.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n",
                                          encoding="utf-8")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("step", choices=["listing", "fetch", "measure", "config", "expect"])
    ap.add_argument("--stage-report", help="expect: the report of scripts/stage.py")
    ap.add_argument("--procs", type=int, default=3)
    a = ap.parse_args(argv)
    CACHE.mkdir(parents=True, exist_ok=True)
    if a.step == "listing":
        listing = list_export()
        LISTING.write_text(json.dumps(listing, ensure_ascii=False), encoding="utf-8")
        with urllib.request.urlopen(HTTPS + "last_export.txt", timeout=60) as r:
            (CACHE / "last_export.txt").write_bytes(r.read())
        print(f"objects: {len(listing)}")
        return 0
    if a.step == "expect":
        print(f"works with expectations: {len(expectations(a.stage_report)['works'])}")
        return 0
    listing = read_listing()
    if a.step == "fetch":
        return 1 if download(wanted(works_resolved(), listing), listing, a.procs) else 0
    if a.step == "measure":
        rows = measure(works_resolved(), listing, a.procs)
        MEASURE.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        print(json.dumps(totals(rows), indent=1))
        return 0
    added = add_works(listing)
    need = {}
    for w in added:
        for p in (w["hebrew"]["path"], w["english"]["path"]):
            if p and not same_in_snapshot(p, listing):
                need[p] = listing[p][0]
    if download(need, listing):
        return 1
    for w in added:      # schemas of added works that the snapshot does not hold
        rel = gen.schema_filename(w["title"])
        if not (DEFAULT_DEST / rel).exists():
            _, err = fetch(rel, fl.cache_dir(), None)
            if err:
                print(f"no schema for {w['title']}: {err}")
    cfg = pin(listing, (CACHE / "last_export.txt").read_text(encoding="utf-8").strip())
    print(f"added or repaired works: {len(added)}; works with fills: {len(cfg['works'])}")
    from scripts import main_text
    return main_text.apply()             # the fills of the corrected works are its own, not merged's


if __name__ == "__main__":
    sys.exit(main())
