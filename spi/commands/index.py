"""spi build-trees / scopes / size: scope trees (no model), the scope tree + cards, and the LFS data size."""
import json
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

MAX_WORKERS = 3


def scope_md_paths(works, out_dir) -> list:
    """Every scope markdown of the listed works (default, by-perek and alt trees), from each work's scopes.json."""
    from corpus import gen
    out = []
    for w in works:
        rec = gen.read_scopes_json(out_dir, gen.work_slug(w["title"]))
        if rec:
            out.extend(Path(out_dir) / s["file"] for s in rec["scopes"])
    return out


def _build_one(md: str):
    from index import trees
    try:
        trees.write_scope_tree(md)
        return md, None
    except Exception as e:  # noqa: BLE001 - report the scope, keep going
        return md, f"{type(e).__name__}: {e}"


def build_trees(paths, workers=MAX_WORKERS, max_seconds=None, force=False, report=print) -> dict:
    """Build the missing or stale trees. Returns {'scopes', 'built', 'skipped', 'errors', 'deferred'}."""
    from index import trees
    workers = max(1, min(int(workers), MAX_WORKERS))
    todo = [p for p in paths if force or not trees.tree_is_current(p)]
    res = {"scopes": len(paths), "built": 0, "skipped": len(paths) - len(todo), "errors": 0, "deferred": 0}
    deadline = time.time() + max_seconds if max_seconds else None
    it = iter(todo)
    pending = set()
    errors = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        exhausted = False
        while pending or not exhausted:
            while not exhausted and len(pending) < workers * 2 and not (deadline and time.time() > deadline):
                try:
                    pending.add(ex.submit(_build_one, str(next(it))))
                except StopIteration:
                    exhausted = True
            if not pending:
                break
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for f in done:
                md, err = f.result()
                if err:
                    res["errors"] += 1
                    errors.append((md, err))
                else:
                    res["built"] += 1
            if deadline and time.time() > deadline and not exhausted and not pending:
                break
        res["deferred"] = len(list(it)) if not exhausted else 0
    for md, err in errors[:10]:
        print(f"error: {md}: {err}", file=sys.stderr)
    return res


def _build_trees(args) -> int:
    from corpus import gen
    from corpus.snapshot import works_for_list
    out_dir = Path(args.out) if args.out else gen.DEFAULT_OUT
    works = works_for_list(args.list)
    paths = scope_md_paths(works, out_dir)
    if args.dry_run:
        from index import trees
        todo = sum(1 for p in paths if args.force or not trees.tree_is_current(p))
        print(f"scopes: {len(paths)} to build: {todo}")
        return 0
    res = build_trees(paths, workers=args.workers, max_seconds=args.max_seconds, force=args.force)
    print(f"scopes: {res['scopes']} built: {res['built']} skipped: {res['skipped']} errors: {res['errors']} "
          f"deferred: {res['deferred']}")
    return 1 if res["errors"] else 0


def _scopes(args) -> int:
    from index.scopes import run_scopes
    return run_scopes(args.list)


def _size(args) -> int:
    from corpus import gen
    from index.scopes import size_report
    rep = size_report(gen.REPO / "data", gen.REPO / "reports" / "data-size.md")
    print(f"lfs data GB: {rep['total_gb']:.3f}")
    print(f"free disk GB: {rep['free_gb']:.1f}")
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("build-trees", help="write <slug>.tree.json beside each scope markdown (no model, resumable)")
    p.add_argument("--list", required=True, choices=["all", "core", "stress"])
    p.add_argument("--dry-run", action="store_true", help="print `scopes: S to build: B` and build nothing")
    p.add_argument("--force", action="store_true", help="rebuild even when the tree is current")
    p.add_argument("--workers", type=int, default=MAX_WORKERS, help=f"parallel builders (capped at {MAX_WORKERS})")
    p.add_argument("--max-seconds", type=int, default=None, help="stop starting new builds after N seconds")
    p.add_argument("--out")
    p.set_defaults(func=_build_trees)

    p = subparsers.add_parser("scopes", help="write data/scope_tree.json and data/cards.jsonl (no model)")
    p.add_argument("--list", default="all", choices=["all", "core", "stress"])
    p.set_defaults(func=_scopes)

    p = subparsers.add_parser("size", help="write reports/data-size.md (LFS data size and free disk)")
    p.set_defaults(func=_size)
