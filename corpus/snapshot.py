"""Pinned, resumable snapshot of the Sefaria export (see corpus/select.py for the version rule).

Copies table_of_contents.json, last_export.txt, schemas/*.json, links/*.csv and, per listed work, the chosen
Hebrew/source version plus English merged.json, keeping bucket paths, over parallel HTTPS. Re-runs copy only
missing files. MANIFEST.json records the bucket's last_export, the version rule and per-file sha256 + bytes.
"""
import hashlib
import json
import shutil
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from corpus import select as sel
from corpus.bucket import BUCKET, DEFAULT_DATA, HTTPS, cached_listing, json_listing

DEFAULT_DEST = DEFAULT_DATA / "snapshot"
REPO_MANIFEST = sel.REPO / "data" / "snapshot-MANIFEST.json"


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def other_listing(data_dir=DEFAULT_DATA) -> dict:
    """Sizes for the root files, schemas/ and links/ (cached)."""
    d = Path(data_dir) / "cache"
    out = {}
    out.update(cached_listing(d / "root-listing.txt", BUCKET + "*.*"))
    out.update(cached_listing(d / "schemas-listing.txt", BUCKET + "schemas/*"))
    out.update(cached_listing(d / "links-listing.txt", BUCKET + "links/*"))
    return out


def plan_files(works, other: dict, listing: dict) -> dict:
    """{relpath: expected_bytes_or_None} for everything the snapshot needs, in a stable order."""
    need = {}
    for p, size in other.items():
        if p in ("table_of_contents.json", "last_export.txt") or p.startswith(("schemas/", "links/")):
            need[p] = size
    for w in works:
        for side in ("hebrew", "english"):
            p = w[side]["path"]
            if p and (side == "english" or w[side].get("exists", True)):
                need[p] = listing.get(p)
    return need


def missing_files(dest: Path, need: dict) -> dict:
    """Files absent or with the wrong size (a half-written file never has a final name)."""
    out = {}
    for p, size in need.items():
        f = Path(dest) / p
        if not f.exists() or (size is not None and f.stat().st_size != size):
            out[p] = size
    return out


def disk_guard(free_bytes: int, need_bytes: int):
    """None when fine, else a clear message (stop when free < 2x what will be copied)."""
    if free_bytes < 2 * need_bytes:
        return (f"not enough free disk: {free_bytes/1e9:.1f} GB free, need at least "
                f"{2*need_bytes/1e9:.1f} GB (2x the {need_bytes/1e9:.2f} GB to copy)")
    return None


def fetch(rel_path: str, dest: Path, expected, retries=3):
    target = Path(dest) / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    err = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(HTTPS + quote(rel_path, safe="/"), timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            if expected is not None and part.stat().st_size != expected:
                raise IOError(f"size {part.stat().st_size} != expected {expected}")
            part.replace(target)
            return rel_path, None
        except Exception as e:  # noqa: BLE001 - report and retry
            err = f"{type(e).__name__}: {e}"
            time.sleep(1 + attempt * 2)
    part.unlink(missing_ok=True)
    return rel_path, err


def download(todo: dict, dest: Path, workers=8, max_seconds=None, fetcher=fetch):
    """Download `todo` in parallel; stops submitting after max_seconds. Returns (done, failed {path: err})."""
    start = time.time()
    done, failed = 0, {}

    def job(item):
        if max_seconds is not None and time.time() - start > max_seconds:
            return item[0], "skipped: time slice used"
        return fetcher(item[0], dest, item[1])

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for p, err in ex.map(job, list(todo.items())):
            if err is None:
                done += 1
            else:
                failed[p] = err
    return done, failed


def build_manifest(dest: Path, need: dict, works, list_name, previous=None) -> dict:
    """Hash every needed file (reusing previous hashes for unchanged sizes)."""
    dest = Path(dest)
    prev = (previous or {}).get("files", {})
    files = {}

    def one(p):
        size = (dest / p).stat().st_size
        old = prev.get(p)
        if old and old["bytes"] == size:
            return p, old
        return p, {"sha256": sha256_file(dest / p), "bytes": size}

    with ThreadPoolExecutor(max_workers=4) as ex:
        for p, meta in ex.map(one, [p for p in need if (dest / p).exists()]):
            files[p] = meta
    chosen = {}
    for w in works:
        chosen[w["title"]] = {
            "hebrew": {"path": w["hebrew"]["path"], "versionTitle": w["hebrew"]["versionTitle"],
                       "source": w["hebrew"]["source"]},
            "english": {"path": w["english"]["path"], "source": w["english"]["source"]},
        }
    le = (dest / "last_export.txt")
    return {
        "bucket": BUCKET,
        "last_export": le.read_text(encoding="utf-8").strip() if le.exists() else None,
        "list": list_name,
        "version_rule": sel.VERSION_RULE,
        "files": files,
        "works": chosen,
    }


def verify(dest: Path):
    """Re-hash every file in MANIFEST.json. Returns (verified, mismatched, missing)."""
    dest = Path(dest)
    man = json.loads((dest / "MANIFEST.json").read_text(encoding="utf-8"))
    items = list(man["files"].items())

    def one(it):
        p, meta = it
        f = dest / p
        if not f.exists():
            return "missing"
        return "ok" if f.stat().st_size == meta["bytes"] and sha256_file(f) == meta["sha256"] else "bad"

    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(one, items))
    return res.count("ok"), res.count("bad"), res.count("missing")


def works_for_list(name, config_dir=sel.CONFIG):
    resolved = json.loads((Path(config_dir) / "works.resolved.json").read_text(encoding="utf-8"))["works"]
    by_title = {w["title"]: w for w in resolved}
    return [by_title[t] for t, _ in sel.read_list(name, config_dir)]


def run_snapshot(list_name, dest=DEFAULT_DEST, do_verify=False, max_seconds=None, workers=8,
                 data_dir=DEFAULT_DATA, config_dir=sel.CONFIG, repo_manifest=REPO_MANIFEST) -> int:
    dest = Path(dest)
    if do_verify:
        v, m, k = verify(dest)
        print(f"verified: {v} mismatched: {m} missing: {k}")
        return 1 if (m or k) else 0
    works = works_for_list(list_name, config_dir)
    need = plan_files(works, other_listing(data_dir), json_listing(data_dir))
    todo = missing_files(dest, need)
    total = sum(s or 0 for s in todo.values())
    dest.mkdir(parents=True, exist_ok=True)
    msg = disk_guard(shutil.disk_usage(dest).free, total)
    if msg:
        print(msg)
        return 2
    print(f"needed files: {len(need)}; to copy: {len(todo)} ({total/1e9:.2f} GB)")
    done, failed = download(todo, dest, workers=workers, max_seconds=max_seconds)
    print(f"copied: {done}; failed or deferred: {len(failed)}")
    for p, e in list(failed.items())[:5]:
        print(f"  {p}: {e}")
    if failed:
        print("incomplete: re-run to resume")
        return 75
    mpath = dest / "MANIFEST.json"
    previous = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else None
    man = build_manifest(dest, need, works, list_name, previous)
    text = json.dumps(man, ensure_ascii=False, indent=1) + "\n"
    mpath.write_text(text, encoding="utf-8")
    Path(repo_manifest).parent.mkdir(parents=True, exist_ok=True)
    Path(repo_manifest).write_text(text, encoding="utf-8")
    nbytes = sum(f["bytes"] for f in man["files"].values())
    print(f"snapshot complete: {len(man['files'])} files, {nbytes/1e9:.2f} GB, last_export {man['last_export']}")
    return 0
