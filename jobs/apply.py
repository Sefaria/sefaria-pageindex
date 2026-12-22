"""spi apply: write accepted summaries into the tree JSON by ref (prefix_summary and summary), idempotent."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from jobs import gates
from jobs.common import Scope, append_jsonl, apply_ledger_path, now_iso, selection, shards_root


def pending(scope: Scope, shards_dir: Path | None = None) -> dict:
    """{ref: summary} of accepted summaries whose tree node does not carry them yet (internal nodes only)."""
    sdir = (Path(shards_dir) if shards_dir else shards_root()) / scope.slug
    accepted, _ = gates.accepted_state(scope, sdir)
    todo = {}
    for ref, summ in accepted.items():
        node = scope.nodes.get(ref)
        if node is None or not node.get("nodes"):
            continue
        if node.get("prefix_summary") != summ or node.get("summary") != summ:
            todo[ref] = summ
    return todo


def record_changed(path: Path, slug: str) -> None:
    """Adds the slug to the changed list and syncs it, so it is on disk before its tree is replaced."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if slug in text.splitlines():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(("\n" if text and not text.endswith("\n") else "") + slug + "\n")
        f.flush()
        os.fsync(f.fileno())


def apply_scope(slug: str, dry_run: bool = False, shards_dir=None, scopes_dir=None, changed: Path | None = None) -> int:
    scope = Scope(slug, scopes_dir)
    todo = pending(scope, shards_dir)
    if dry_run:
        return len(todo)
    if todo:
        for ref, summ in todo.items():
            scope.nodes[ref]["prefix_summary"] = summ
            scope.nodes[ref]["summary"] = summ
        if changed:                              # first: a pass that dies here over-lists, never loses a scope
            record_changed(changed, slug)
        tmp = scope.tree_path.with_name(scope.tree_path.name + ".tmp")
        tmp.write_text(json.dumps(scope.tree, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, scope.tree_path)
    append_jsonl(apply_ledger_path(), {"scope": slug, "applied": len(todo), "at": now_iso()})
    return len(todo)


def has_new_output(slug: str, since: float, shards_dir=None) -> bool:
    d = (Path(shards_dir) if shards_dir else shards_root()) / slug
    return d.is_dir() and any(p.stat().st_mtime >= since for p in d.glob("*.out.json"))


def run(args) -> int:
    """--since STAMP limits the pass to scopes with output newer than the stamp file, which is then moved to this
    pass's start time; --changed FILE adds the slugs of the trees that changed (the keyword index refreshes them)."""
    slugs = selection(args)
    stamp = getattr(args, "since", None)
    stamp = Path(stamp) if stamp else None
    started = time.time()
    if stamp and stamp.exists():
        since = stamp.stat().st_mtime
        slugs = [s for s in slugs if has_new_output(s, since)]
    out = getattr(args, "changed", None)
    out = Path(out) if out else None
    total = 0
    for s in slugs:
        n = apply_scope(s, args.dry_run, changed=out)
        total += n
        if n and out and not args.dry_run:
            print(f"changed: {s}", flush=True)
    if args.dry_run:
        print(f"trees: {len(slugs)} to apply: {total}")
        return 0
    if stamp:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        os.utime(stamp, (started, started))
    print(f"trees: {len(slugs)} applied: {total}")
    return 0
