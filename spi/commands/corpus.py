"""spi select / snapshot / tokens: work lists, pinned snapshot, token report."""
from pathlib import Path


def _select(args) -> int:
    from corpus.select import run_select
    return run_select(compare=args.compare_versions, refresh=args.refresh)


def _snapshot(args) -> int:
    from corpus.snapshot import DEFAULT_DEST, run_snapshot
    return run_snapshot(args.list, dest=Path(args.dest) if args.dest else DEFAULT_DEST,
                        do_verify=args.verify, max_seconds=args.max_seconds, workers=args.workers)


def _tokens(args) -> int:
    from corpus.snapshot import DEFAULT_DEST
    from corpus.tokens import run_tokens
    return run_tokens(dest=Path(args.dest) if args.dest else DEFAULT_DEST)


def register(subparsers) -> None:
    p = subparsers.add_parser("select", help="write config/works.{all,core,stress}.txt")
    p.add_argument("--compare-versions", metavar="TSV", help="compare Hebrew version choices with a versions.tsv")
    p.add_argument("--refresh", action="store_true", help="re-list the bucket instead of using the cache")
    p.set_defaults(func=_select)

    p = subparsers.add_parser("snapshot", help="copy the pinned subset of gs://sefaria-export (resumable)")
    p.add_argument("--list", required=True, choices=["all", "core", "stress"])
    p.add_argument("--verify", action="store_true", help="re-hash every file against MANIFEST.json")
    p.add_argument("--dest")
    p.add_argument("--max-seconds", type=int, default=None, help="stop starting new downloads after N seconds")
    p.add_argument("--workers", type=int, default=8)
    p.set_defaults(func=_snapshot)

    p = subparsers.add_parser("tokens", help="measure chars/token on real segments, write reports/hebrew-tokens.md")
    p.add_argument("--dest")
    p.set_defaults(func=_tokens)
