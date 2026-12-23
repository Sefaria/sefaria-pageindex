"""Swap the staged works into data/, atomically per work. RUN ONLY WHILE THE SUMMARY JOB IS PAUSED.

  python scripts/swap.py --dry-run                 what would change; writes nothing
  python scripts/swap.py                           swap, then rebuild scope_tree.json and cards.jsonl

Per work: the new scope files replace the old ones; summaries (and catalogue notes) of every node whose text did not
change are carried over, in the trees and in data/shards; rows of changed or vanished nodes leave the shard inputs
and outputs so the job asks for them again. Everything replaced or removed goes to the backup folder, and the files
that are new are listed in <backup>/added-files.txt. A journal written before the first move lets a crashed swap be
rolled back on the next run. data/.swap-run.json records the finished works, so that the re-run of an interrupted
swap (same backup folder) ends where an uninterrupted one would. A swap of the live data holds the writers' locks.
The slugs the keyword index must refresh are written to <backup>/keyword-refresh.txt.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from corpus.bucket import DEFAULT_DATA  # noqa: E402
from jobs import shards as js  # noqa: E402
from spi.paths import BUILD_DIR  # noqa: E402

STAGING = DEFAULT_DATA / "staging" / "scopes"
BACKUPS = DEFAULT_DATA / "staging" / "backup"
FILE_SUFFIXES = (".md", ".sidecar.jsonl", ".tree.json")
CARRY = ("note", "note_source", "note_book_id")


def read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def dump(obj, indent=None) -> str:
    if indent is None:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    return json.dumps(obj, ensure_ascii=False, indent=indent)


def text_hashes(scopes_dir: Path, slug: str) -> dict:
    """{ref: hash of the body text under that node} of one scope (headings excluded)."""
    md = scopes_dir / f"{slug}.md"
    side = scopes_dir / f"{slug}.sidecar.jsonl"
    if not md.exists() or not side.exists():
        return {}
    lines = md.read_text(encoding="utf-8").split("\n")
    out = {}
    with open(side, encoding="utf-8") as f:
        for ln in f:
            if ln.strip():
                r = json.loads(ln)
                body = "\n".join(x for x in lines[r["line_start"] - 1:r["line_end"]] if x and not x.startswith("#"))
                out[r["ref"]] = hashlib.sha1(body.encode("utf-8")).digest()
    return out


def walk(nodes):
    for n in nodes:
        yield n
        yield from walk(n.get("nodes") or [])


def child_refs(node: dict) -> list:
    return [n["title"] for n in node.get("nodes") or []]


def tree_nodes(scopes_dir: Path, slug: str) -> dict:
    t = read_json(scopes_dir / f"{slug}.tree.json")
    return {n["title"]: n for n in walk(t.get("structure") or [])} if t else {}


class WorkPlan:
    """What swapping one staged work does. Built from disk; nothing is written until apply()."""

    def __init__(self, data: Path, staging: Path, work_slug: str):
        self.data, self.staging, self.slug = data, staging, work_slug
        self.scopes_dir, self.shards_dir = data / "scopes", data / "shards"
        new = read_json(staging / f"{work_slug}.scopes.json")
        old = read_json(self.scopes_dir / f"{work_slug}.scopes.json")
        if new is None:
            raise ValueError(f"{work_slug}: unreadable staged scopes.json")
        self.title = new["work"]
        self.new = {s["slug"]: s for s in new["scopes"]}
        self.old = {s["slug"]: s for s in (old or {}).get("scopes", [])}
        missing = [s for s in self.new for suf in FILE_SUFFIXES if not (staging / (s + suf)).exists()]
        if missing:
            raise ValueError(f"{work_slug}: staged files missing for {sorted(set(missing))[:3]}")
        lost_alt = [s for s, r in self.old.items()
                    if r.get("layout", "").startswith("by-") and r["layout"] != "by-perek" and s not in self.new]
        if lost_alt:
            raise ValueError(f"{work_slug}: staging lacks the alt-struct scope(s) {lost_alt}")
        self.added = sorted(set(self.new) - set(self.old))
        self.removed = sorted(set(self.old) - set(self.new))
        same = sorted(set(self.old) & set(self.new))
        # the sidecar too: a work can keep its words and change the version they are credited to
        self.changed = [s for s in same if any(not (self.scopes_dir / (s + suf)).exists()
                                               or (self.scopes_dir / (s + suf)).read_bytes()
                                               != (staging / (s + suf)).read_bytes()
                                               for suf in (".md", ".sidecar.jsonl"))]
        self.old_hash = {s: text_hashes(self.scopes_dir, s) for s in self.old}
        self.new_hash = {s: text_hashes(staging, s) for s in self.new}
        self.kept = self.invalid = 0
        self._shards = None

    def layout(self, slug, table):
        return table[slug].get("layout", "default")

    def home(self, old_slug: str, ref: str):
        """The staged scope where `ref` of old scope `old_slug` has the same text, or None."""
        h = self.old_hash.get(old_slug, {}).get(ref)
        if h is None:
            return None
        if self.new_hash.get(old_slug, {}).get(ref) == h:
            return old_slug
        lay = self.layout(old_slug, self.old)
        for s in self.new:
            if self.layout(s, self.new) == lay and self.new_hash[s].get(ref) == h:
                return s
        return None

    def shards(self):
        """(files to write {path: text}, paths to move to backup). Counts kept and invalidated accepted summaries."""
        if self._shards is not None:
            return self._shards
        writes, drops = {}, []
        moved: dict = {}          # new slug -> [(input row, summaries, state, level)]
        new_nodes: dict = {}
        carried = None            # {slug: tree with notes carried}, built only for a regrouped node

        def regrouped(slug, row):
            """True when the node's children differ from those the row was built from (an amud level came in under
            a perek)."""
            if slug not in new_nodes:
                new_nodes[slug] = tree_nodes(self.staging, slug)
            node = new_nodes[slug].get(row["ref"])
            return node is not None and "children" in row and child_refs(node) != [c["ref"] for c in row["children"]]

        def notes_now(slug, ref):
            """The row's notes as jobs.shards will read them after the swap (node and direct children)."""
            nonlocal carried
            carried = carried or {s: {n["title"]: n for n in walk(json.loads(t).get("structure") or [])}
                                  for s, t in self.trees().items()}
            nodes = carried[slug]
            return [{"ref": c, "note": nodes[c]["note"]} for c in [ref, *child_refs(nodes[ref])]
                    if str(nodes[c].get("note") or "").strip()]

        self.kept = self.invalid = 0
        for old_slug in sorted(self.old):
            sdir = self.shards_dir / old_slug
            if not sdir.is_dir():
                continue
            gone = old_slug in self.removed
            for p in sorted(sdir.glob("*.in.json")):
                n = p.name.split(".")[0]
                inp = read_json(p)
                if not n.isdigit() or inp is None:
                    continue
                out_p, state_p = sdir / f"{n}.out.json", sdir / f"{n}.state.json"
                out = read_json(out_p)
                state = read_json(state_p) or {}
                answered = {}
                for r in (out or {}).get("rows") or []:
                    if isinstance(r, dict) and isinstance(r.get("summary"), str):
                        answered.setdefault(r.get("ref"), []).append(r)
                keep, renoteed = [], False
                for row in inp["rows"]:
                    ref = row["ref"]
                    home = self.home(old_slug, ref)
                    if ref in answered:
                        if home:
                            self.kept += 1
                        else:
                            self.invalid += 1
                    if home and regrouped(home, row):
                        if ref not in answered:
                            home = None          # the job packs it again once the new children have summaries
                        elif "notes" in row and row["notes"] != notes_now(home, ref):
                            # keep the answer: jobs.shards drops the output of an input whose notes look stale
                            row, renoteed = {**row, "notes": notes_now(home, ref)}, True
                    if home == old_slug and not gone:
                        keep.append(row)
                    elif home and (ref in answered or ref in state):
                        moved.setdefault(home, []).append((row, answered.get(ref, []), state.get(ref), inp.get("level")))
                if len(keep) == len(inp["rows"]) and not gone and not renoteed:
                    continue
                if not keep:
                    drops += [x for x in (p, out_p, state_p, sdir / f"{n}.judge.json") if x.exists()]
                    continue
                refs = {r["ref"] for r in keep}
                writes[p] = dump({**inp, "notes_sha": js.notes_sha(keep), "rows": keep}, 1)
                if out is not None:
                    rows = [r for ref in (r["ref"] for r in keep) for r in answered.get(ref, [])]
                    if rows:
                        writes[out_p] = dump({**out, "rows": rows}, 1)
                    else:
                        drops.append(out_p)
                if state_p.exists():
                    writes[state_p] = dump({k: v for k, v in state.items() if k in refs}, 1)
            if gone:
                drops += [x for x in sorted(sdir.rglob("*")) if x.is_file() and x not in drops]
        for slug, items in sorted(moved.items()):
            sdir = self.shards_dir / slug
            n = max([int(p.name.split(".")[0]) for p in sdir.glob("*.in.json") if p.name.split(".")[0].isdigit()],
                    default=0) + 1
            rows = [i[0] for i in items]
            writes[sdir / f"{n}.in.json"] = dump({"scope": slug, "shard": n, "level": items[0][3],
                                                   "notes_sha": js.notes_sha(rows), "rows": rows}, 1)
            out_rows = [r for i in items for r in i[1]]
            if out_rows:
                writes[sdir / f"{n}.out.json"] = dump({"rows": out_rows}, 1)
            states = {i[0]["ref"]: i[2] for i in items if i[2] is not None}
            if states:
                writes[sdir / f"{n}.state.json"] = dump(states, 1)
        self._shards = (writes, drops)
        return self._shards

    def trees(self) -> dict:
        """{slug: tree text}: the staged tree with the live summaries and notes of unchanged nodes."""
        old_nodes = {s: tree_nodes(self.scopes_dir, s) for s in self.old}
        carry: dict = {}
        for old_slug, nodes in old_nodes.items():
            for ref, node in nodes.items():
                note = {k: node[k] for k in CARRY if k in node}
                if note:      # a note names the ref, not its text: it stays wherever the ref stays
                    for s in self.new:
                        if ref in self.new_hash[s]:
                            carry.setdefault((s, ref), {}).update(note)
                summ = node.get("prefix_summary") or node.get("summary")
                home = self.home(old_slug, ref) if summ else None
                if home:
                    carry.setdefault((home, ref), {}).update(prefix_summary=summ, summary=summ)
        out = {}
        for slug in self.new:
            tree = read_json(self.staging / f"{slug}.tree.json")
            for node in walk(tree.get("structure") or []):
                node.update(carry.get((slug, node["title"]), {}))
            out[slug] = dump(tree)
        return out

    def summary(self) -> dict:
        self.shards()
        return {"work": self.title, "slug": self.slug, "scopes_added": self.added, "scopes_removed": self.removed,
                "scopes_changed": self.changed, "summaries_kept": self.kept, "summaries_invalidated": self.invalid}

    def operations(self):
        """(writes {dest: text or source Path}, drops [path])."""
        writes, drops = self.shards()
        writes, drops = dict(writes), list(drops)
        trees = self.trees()
        for slug in self.new:
            writes[self.scopes_dir / f"{slug}.md"] = self.staging / f"{slug}.md"
            writes[self.scopes_dir / f"{slug}.sidecar.jsonl"] = self.staging / f"{slug}.sidecar.jsonl"
            writes[self.scopes_dir / f"{slug}.tree.json"] = trees[slug]
        writes[self.scopes_dir / f"{self.slug}.scopes.json"] = self.staging / f"{self.slug}.scopes.json"
        for slug in self.removed:
            drops += [p for p in (self.scopes_dir / (slug + suf) for suf in FILE_SUFFIXES) if p.exists()]
        return writes, drops


# ------------------------------------------------------------------ journalled file swap

def journal_path(data: Path) -> Path:
    return data / ".swap-journal.json"


def run_path(data: Path) -> Path:
    """What an unfinished swap has done so far."""
    return data / ".swap-run.json"


def write_atomic(path: Path, text: str):
    part = path.with_name(path.name + ".part")
    with open(part, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def copy_whole(src: Path, dest: Path):
    """Copy so that `dest` either does not exist or is complete."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with open(src, "rb") as f, open(part, "wb") as g:
        shutil.copyfileobj(f, g)
        g.flush()
        os.fsync(g.fileno())
    shutil.copystat(src, part)
    os.replace(part, dest)


def free_name(path: Path) -> Path:
    """`path`, or a numbered sibling if an earlier commit already saved a file there."""
    n, out = 0, path
    while out.exists():
        n += 1
        out = path.with_name(f"{path.name}.~{n}~")
    return out


def record_added(backup: Path, rel: list):
    path = backup / "added-files.txt"
    old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    backup.mkdir(parents=True, exist_ok=True)
    write_atomic(path, "".join(x + "\n" for x in sorted(set(old) | set(rel))))


def rollback(data: Path) -> bool:
    """Undo the work a crashed run left half-swapped."""
    j = read_json(journal_path(data))
    if j is None:
        return False
    for dest, saved in j["entries"]:
        dest = Path(dest)
        dest.with_name(dest.name + ".swap").unlink(missing_ok=True)
        if saved is None:
            dest.unlink(missing_ok=True)
        elif Path(saved).exists():      # backups appear only complete (copy_whole)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(saved, dest)
    if "run" in j:
        if j["run"] is None:
            run_path(data).unlink(missing_ok=True)
        else:
            write_atomic(run_path(data), dump(j["run"]))
    journal_path(data).unlink()
    return True


def commit(data: Path, backup: Path, writes: dict, drops: list, done=None):
    """Stage every new file beside its target, journal, then rename. All or nothing for one work.
    `done` records the work in the run file; a rollback puts the run file back."""
    ready, entries = [], []
    try:
        for dest, src in writes.items():
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".swap")
            if isinstance(src, Path):
                shutil.copyfile(src, tmp)
            else:
                tmp.write_text(src, encoding="utf-8")
            ready.append((tmp, dest))
        for dest in list(writes) + drops:
            saved = free_name(backup / dest.relative_to(data)) if dest.exists() else None
            entries.append([str(dest), str(saved) if saved else None])
        write_atomic(journal_path(data), json.dumps({"entries": entries, "run": read_json(run_path(data))}))
        for dest, saved in entries:
            if saved:
                copy_whole(Path(dest), Path(saved))
        record_added(backup, [str(Path(d).relative_to(data)) for d, saved in entries if saved is None])
        for tmp, dest in ready:
            os.replace(tmp, dest)
        for dest in drops:
            dest.unlink(missing_ok=True)
        if done:
            done()
    except BaseException:
        rollback(data)
        for tmp, _ in ready:
            tmp.unlink(missing_ok=True)
        raise
    journal_path(data).unlink()


def prune_empty(shards_dir: Path, slugs):
    """Remove the shard folders of removed scopes once nothing is left in them."""
    for slug in slugs:
        d = shards_dir / slug
        if d.is_dir() and not any(p.is_file() for p in d.rglob("*")):
            shutil.rmtree(d)


def remap_notes(data: Path, plans_slugs: dict, backup: Path) -> int:
    """Point data/notes.jsonl rows at the new scope slugs. plans_slugs = {old slug: (plan)}."""
    path = data / "notes.jsonl"
    if not path.exists():
        return 0
    changed, out = 0, []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            r = json.loads(ln)
            scopes = r.get("scopes") or []
            new = set()
            for s in scopes:
                plan = plans_slugs.get(s)
                if plan is None:
                    new.add(s)
                    continue
                new.update(n for n in plan.new if r.get("ref") in plan.new_hash[n])
            if sorted(new) != sorted(scopes):
                r["scopes"] = sorted(new)
                changed += 1
                ln = json.dumps(r, ensure_ascii=False) + "\n"
            out.append(ln)
    if changed:
        if not (backup / "notes.jsonl").exists():
            copy_whole(path, backup / "notes.jsonl")
        tmp = path.with_name(path.name + ".swap")
        tmp.write_text("".join(out), encoding="utf-8")
        os.replace(tmp, path)
    return changed


def job_running() -> list:
    """PIDs of summary-job processes (python -m jobs.runner or spi apply/shards)."""
    pids = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == os.getpid():
            continue
        try:
            argv = (p / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if not argv or b"python" not in os.path.basename(argv[0]):
            continue
        spi = any(os.path.basename(a) == b"spi" and argv[i + 1:i + 2] in ([b"apply"], [b"shards"])
                  for i, a in enumerate(argv))
        if spi or b"jobs.runner" in argv or b"jobs.apply" in argv:
            pids.append(int(p.name))
    return pids


def writer_locks() -> list:
    """The lock files of the writers of data/ (spi apply, jobs/runner.py), overridable the same way."""
    work = Path(os.environ.get("JOBS_WORK_DIR") or BUILD_DIR / "jobs-work")
    return [work / "apply.lock", Path(os.environ.get("JOBS_LOCK") or work / "runner.lock")]


def take_locks():
    """(open locked files, None), or (None, the path another process holds). Closing the files releases them."""
    held = []
    for path in writer_locks():
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            for x in [f] + held:
                x.close()
            return None, path
        held.append(f)
    return held, None


def rebuild_cards(data: Path, backup: Path, saved=None):
    """`saved` marks the run file once the pre-swap card files are kept; None: an earlier attempt kept them."""
    from index.scopes import run_scopes
    names = ("scope_tree.json", "cards.jsonl")
    if saved:
        for name in names:
            if (data / name).exists():
                copy_whole(data / name, data / (name + ".pre-swap"))
        record_added(backup, [n for n in names if not (data / n).exists()])
        saved()
    run_scopes("all", data_dir=data, out_dir=data / "scopes")


def swap(data: Path, staging: Path, backup: Path, dry_run=False, cards=True, only=None, report=None) -> dict:
    data, staging, backup = Path(data), Path(staging), Path(backup)
    if not dry_run and rollback(data):
        print("rolled back the work a previous run left half-swapped")
    run = None if dry_run else read_json(run_path(data))
    if run:
        backup = Path(run["backup"])
        print(f"resuming an unfinished swap: {len(run['works'])} works done, backup {backup}")
    run = run or {"backup": str(backup.resolve()), "works": {}}
    slugs = sorted(p.name[:-len(".scopes.json")] for p in staging.glob("*.scopes.json"))
    if only:
        slugs = [s for s in slugs if s in only]
    errors, works = 0, run["works"]
    for slug in slugs:
        try:
            plan = WorkPlan(data, staging, slug)
            if not (plan.added or plan.removed or plan.changed):
                continue
            prior = works.get(slug, {})

            def union(key, items):
                return sorted(set(prior.get(key, [])) | set(items))

            entry = {"summary": plan.summary(), "old": union("old", plan.old), "new": union("new", plan.new),
                     "removed": union("removed", plan.removed),
                     "refresh": union("refresh", plan.added + plan.removed + plan.changed)}
            if dry_run:
                works[slug] = entry
            else:
                def done(slug=slug, entry=entry):
                    write_atomic(run_path(data), dump({**run, "works": {**works, slug: entry}}))
                    works[slug] = entry

                commit(data, backup, *plan.operations(), done=done)
        except (ValueError, OSError) as e:
            errors += 1
            works.clear()
            works.update((read_json(run_path(data)) or {}).get("works", {}) if not dry_run else {})
            print(f"error: {slug}: {e}", file=sys.stderr)
    rows = [works[s]["summary"] for s in sorted(works)]
    totals = {"works": len(rows), "errors": errors}
    for k in ("scopes_added", "scopes_removed", "scopes_changed"):
        totals[k] = sum(len(s[k]) for s in rows)
    for k in ("summaries_kept", "summaries_invalidated"):
        totals[k] = sum(s[k] for s in rows)
    refresh = {x for w in works.values() for x in w["refresh"]}
    if report:
        Path(report).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    if not dry_run:
        backup.mkdir(parents=True, exist_ok=True)
        for w in works.values():
            prune_empty(data / "shards", w["removed"])
        listing = backup / "keyword-refresh.txt"
        if refresh or not listing.exists():
            write_atomic(listing, "".join(s + "\n" for s in sorted(refresh)))
        note_plans = {}
        for w in works.values():
            new_hash = {n: set(text_hashes(staging, n)) for n in w["new"] if (staging / f"{n}.md").exists()}
            plan = argparse.Namespace(new=list(new_hash), new_hash=new_hash)
            note_plans.update({old: plan for old in w["old"]})
        totals["note_rows_remapped"] = remap_notes(data, note_plans, backup)
        if cards and refresh:
            def saved():
                run["cards_saved"] = True
                write_atomic(run_path(data), dump(run))

            rebuild_cards(data, backup, None if run.get("cards_saved") else saved)
        if not errors:      # after an error the next run adds to this one
            run_path(data).unlink(missing_ok=True)
        totals["backup"] = str(backup)
    totals["keyword_refresh_slugs"] = len(refresh)
    return totals


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", default=str(REPO / "data"))
    ap.add_argument("--staging", default=str(STAGING))
    ap.add_argument("--backup", default=str(BACKUPS / time.strftime("%Y%m%d-%H%M%S")))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-cards", action="store_true", help="do not rebuild scope_tree.json and cards.jsonl")
    ap.add_argument("--only", nargs="*", help="work slugs")
    ap.add_argument("--report", help="write one JSON line per changed work")
    a = ap.parse_args(argv)
    locks = []      # held until this function returns
    live = {(REPO / "data").resolve(), Path(DEFAULT_DATA).resolve()}
    if not a.dry_run and Path(a.data).resolve() in live:      # a rehearsal copy is free
        locks, busy = take_locks()
        if busy:
            print(f"STOP: {busy} is held; a writer of data/ is running, pause it first", file=sys.stderr)
            return 4
        pids = job_running()                                  # a writer started by hand takes no lock
        if pids:
            print(f"STOP: the summary job is running (pids {pids}); pause it first", file=sys.stderr)
            return 4
    totals = swap(Path(a.data).resolve(), a.staging, a.backup, a.dry_run, not a.no_cards, a.only, a.report)
    backup = totals.pop("backup", None)
    print(("DRY RUN, nothing written: " if a.dry_run else f"swapped (backup {backup}): ") + json.dumps(totals))
    for f in locks:
        f.close()
    return 1 if totals["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
