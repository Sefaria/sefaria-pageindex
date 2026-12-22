"""spi links build / spi links <ref>: the link graph (build/links.sqlite) from the Sefaria links snapshot."""
import json
import sys
from pathlib import Path

from spi import paths

DEFAULT_LIMIT = 0  # 0 = every link: a verse can have thousands of commentary links


def _build(args) -> int:
    from corpus.select import CONFIG, read_list
    from corpus.snapshot import DEFAULT_DEST
    from index import links
    config = Path(args.config) if args.config else CONFIG
    works = {title for title, _ in read_list(args.list, config)}
    snapshot = Path(args.snapshot) if args.snapshot else DEFAULT_DEST
    stats = links.build(snapshot, works, out_path=Path(args.db) if args.db else None)
    print(f"links built: rows {stats['rows']} kept {stats['kept']} ends {stats['ends']}")
    return 0


def _lookup(args) -> int:
    from index import links
    db = Path(args.db) if args.db else paths.BUILD_DIR / "links.sqlite"
    try:
        rows = links.lookup(args.ref, db_path=db, type=args.type, category=args.category, limit=args.limit)
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print(f"{r['ref']}\t{r['type']}\t{r['category']}\t(matched {r['matched']})")
        print(f"links: {len(rows)}")
    return 0


def _links(args) -> int:
    if args.ref is None:
        print("usage: spi links build | spi links <ref> [--json] [--type T] [--category C] [--limit N]",
              file=sys.stderr)
        return 2
    if args.ref == "build":
        return _build(args)
    return _lookup(args)


def register(subparsers) -> None:
    p = subparsers.add_parser("links", help="`links build`: write build/links.sqlite; `links <ref>`: look up links")
    p.add_argument("ref", nargs="?", help="a ref such as 'Genesis 1:1', or the word build")
    p.add_argument("--json", action="store_true", help="print the links as a JSON list")
    p.add_argument("--type", help="only links of this connection type")
    p.add_argument("--category", help="only links whose other side has this category")
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="at most N links (default 0 = all)")
    p.add_argument("--db", help="links database (default build/links.sqlite)")
    p.add_argument("--snapshot", help="snapshot directory for `links build` (default the pinned snapshot)")
    p.add_argument("--list", default="all", choices=["all", "core", "stress"], help="work list held (build only)")
    p.add_argument("--config", default=None, help="config directory for the work lists (build only)")
    p.set_defaults(func=_links)
