"""spi gen / split / validate: markdown + sidecar generator, splitter dry-run and validator (see corpus/gen.py)."""
import json
import sys
from pathlib import Path


def _resolved(args):
    from corpus import select as sel
    from corpus.snapshot import works_for_list
    if args.list:
        return works_for_list(args.list)
    resolved = {w["title"]: w for w in json.loads(
        (sel.CONFIG / "works.resolved.json").read_text(encoding="utf-8"))["works"]}
    out = []
    for t in args.title:
        if t not in resolved:
            raise SystemExit(f"unknown work title: {t!r} (not in config/works.resolved.json)")
        out.append(resolved[t])
    return out


def _gen(args) -> int:
    from corpus import gen
    out_dir = Path(args.out) if args.out else gen.DEFAULT_OUT
    if args.report:
        rep = gen.passage_report(out_dir)
        if not rep:
            print("no generated scopes found")
            return 1
        for toks, ref, md in rep[:5]:
            print(f"  {ref}: {toks} tokens ({md})")
        print(f"largest passage: {rep[0][1]} {rep[0][0]} tokens")
        return 0
    if not args.title and not args.list:
        raise SystemExit("spi gen: give a work title, --list <name> or --report")
    works = _resolved(args)
    manifest = gen.load_manifest()
    if args.alt:
        for w in works:
            r = gen.generate_alt_ref_tree(w, args.alt, out_dir=out_dir, manifest=manifest)
            print(f"{w['title']}: {r['slug']}: {r['nodes']} nodes, {r['sections']} sections, {r['leaves']} leaves")
        return 0
    gen_n = skip_n = stub_n = err_n = 0
    for w in works:
        try:
            r = gen.generate_work(w, out_dir, manifest=manifest, force=args.force)
        except Exception as e:  # noqa: BLE001 - report which work, keep going, exit 1 at the end
            err_n += 1
            print(f"error: {w['title']}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if r["status"] == "skipped":
            skip_n += 1
            if len(works) == 1:
                print(f"{r['title']}: up to date")
            continue
        gen_n += 1
        stub_n += 1 if r["stub"] else 0
        if len(works) == 1 or args.verbose:
            print(f"{r['title']}: {r['scopes']} scope(s), {r['nodes']} nodes (unsplit)"
                  + (" [stub]" if r["stub"] else "") + (f", {r['warnings']} warning(s)" if r["warnings"] else ""))
    print(f"works: {len(works)} generated: {gen_n} skipped: {skip_n} stubs: {stub_n} errors: {err_n}")
    return 1 if err_n else 0


def _split(args) -> int:
    from corpus import gen, split as sp
    if not args.dry_run:
        raise SystemExit("spi split only supports --dry-run (spi gen writes the scopes)")
    works = _resolved(args)
    manifest = gen.load_manifest()
    children = over = 0
    for w in works:
        res = gen.plan_work(w, manifest=manifest)
        root = res["root"]
        scopes = res["scopes"]
        n_over = sum(1 for s in scopes if s.over)
        children += len(scopes)
        over += n_over
        extra = f", by-perek {res['perek_root'].n} nodes" if res["perek_root"] else ""
        print(f"{w['title']}: {root.n} nodes, depth {root.depth}, outline {sp.outline_tokens(root)} tokens{extra}"
              f" -> {len(scopes)} child scope(s)" + (f", {n_over} over cap" if n_over else "")
              + (" [stub]" if res["stub"] else ""))
        for s in scopes[: args.show]:
            print(f"    {s.slug}: {s.node.n} nodes, depth {s.node.depth}, outline {sp.outline_tokens(s.node)} "
                  f"tokens" + (f" OVER {','.join(s.over)}" if s.over else ""))
        if len(scopes) > args.show:
            print(f"    ... {len(scopes) - args.show} more")
    print(f"works: {len(works)} children: {children} over cap: {over}")
    return 0


def _validate(args) -> int:
    from corpus import gen, validate as val
    out_dir = Path(args.out) if args.out else gen.DEFAULT_OUT
    if args.list:
        res = val.validate_list(_resolved(args), out_dir)
        for v in res["violations"][: args.show]:
            print(v)
        if len(res["violations"]) > args.show:
            print(f"... {len(res['violations']) - args.show} more violations")
        for t in res["uncovered_titles"][:10]:
            print(f"uncovered: {t}")
        print(f"works: {res['works']} scopes: {res['scopes']} failed: {res['failed']} "
              f"uncovered: {res['uncovered']}")
        return 3 if (res["failed"] or res["uncovered"]) else 0
    if not args.paths:
        raise SystemExit("spi validate: give a markdown path or --list <name>")
    violations, n = val.validate_paths(args.paths)
    for v in violations:
        print(v)
    if violations:
        print(f"failed: {len({v.path for v in violations})} of {n} file(s), {len(violations)} violation(s)")
        return 3
    print(f"ok: {n} file(s)")
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("gen", help="generate scope markdown + sidecar (resumable) / report the largest passage")
    p.add_argument("title", nargs="*", help="work title(s)")
    p.add_argument("--list", choices=["all", "core", "stress"])
    p.add_argument("--report", action="store_true", help="print the largest passage in tokens over generated scopes")
    p.add_argument("--force", action="store_true", help="regenerate even when up to date")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--alt", help="write the thin ref-only tree of a schema alt_struct (e.g. Parasha) instead")
    p.add_argument("--out")
    p.set_defaults(func=_gen)

    p = subparsers.add_parser("split", help="print the child scopes the splitting rule gives (no files written)")
    p.add_argument("title", nargs="*")
    p.add_argument("--list", choices=["all", "core", "stress"])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--show", type=int, default=12, help="child scopes to print per work")
    p.set_defaults(func=_split)

    p = subparsers.add_parser("validate", help="validate scope markdown + sidecar (exit 3 on a breach)")
    p.add_argument("paths", nargs="*")
    p.add_argument("--list", choices=["all", "core", "stress"])
    p.add_argument("--show", type=int, default=30, help="violations to print in list mode")
    p.add_argument("--out")
    p.set_defaults(func=_validate)
