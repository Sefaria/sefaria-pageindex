"""spi kw: keyword search over the whole library, and building, refreshing, checking and grading its index.

    spi kw "<query>" [--scope S] [--work W] [--category C] [--kind leaf|node|card] [--limit N] [--json]
    spi kw build [--scope S ...]      full build beside the live index, then an atomic swap (resumable)
    spi kw refresh --scope S          replace one scope's documents in the live index
    spi kw parity                     compare the indexed leaves of every scope with its sidecar
    spi kw eval                       recall@10 on eval/kw-gold.jsonl, against Sefaria's keyword search
"""
import json
import sys
import time
from pathlib import Path

from spi.paths import BUILD_DIR, REPO

PROXY_URL = "https://www.sefaria.org/api/search-wrapper"
USER_AGENT = "spi-keyword-eval/1.0"
GOLD = REPO / "eval" / "kw-gold.jsonl"
REPORT = REPO / "reports" / "keyword-vs-sefaria.md"


def _build(args) -> int:
    from index import keyword as kw
    res = kw.build(args.data, args.build_dir, scopes=args.scope or None, fresh=args.fresh, min_free_gb=1.5,
                   report=lambda m: print(m, flush=True))
    print(f"works: {res['works']} documents: {res['docs']} seconds: {res['seconds']} "
          f"GB on disk: {res['bytes'] / 1024 ** 3:.2f}")
    return 0


def _refresh(args) -> int:
    from index import keyword as kw
    if not args.scope:
        print("spi kw refresh needs --scope", file=sys.stderr)
        return 2
    for scope in args.scope:
        print(f"scope: {scope} documents: {kw.refresh(scope, args.data, args.build_dir)}")
    return 0


def _parity(args) -> int:
    from index import keyword as kw
    res = kw.parity(args.data, args.build_dir)
    print("each ref is indexed once, from the work's primary layout (default, else by-perek): "
          f"{res['primary']} primary scopes must hold exactly their sidecar leaves; {res['alternate']} "
          "other-layout scopes must have every leaf ref indexed under the primary layout")
    print(f"indexed leaf documents: {res['indexed']} primary sidecar leaves: {res['expected']}")
    for slug, n in res["bad"]:
        print(f"mismatch: {slug}: {n}")
    print(f"scopes: {res['scopes']} missing: {res['missing']} leaf mismatches: {res['mismatches']}")
    return 1 if res["missing"] or res["mismatches"] else 0


def _search(args, query: str) -> int:
    from index import keyword as kw
    if args.scope and len(args.scope) > 1:
        print("search takes one --scope", file=sys.stderr)
        return 2
    hits = kw.Searcher(args.build_dir).search(
        query, limit=args.limit, scope=args.scope[0] if args.scope else None, work=args.work,
        category=args.category, kind=args.kind)
    if args.json:
        print(json.dumps(hits, ensure_ascii=False))
    else:
        for h in hits:
            print(f"{h['score']:8.2f}  {h['kind']:4}  {h['ref']}  [{h['scope']}]\n          {h['snippet']}")
    return 0 if hits else 1


# ---------------------------------------------------------------- eval

def proxy_refs(query: str, client) -> list:
    """The first 10 distinct refs of Sefaria's own keyword search (one hit there per text version)."""
    hebrew = any("א" <= c <= "ת" for c in query)
    body = {"query": query, "type": "text", "size": 60, "field": "naive_lemmatizer" if hebrew else "exact",
            "slop": 10, "source_proj": ["ref"], "sort_method": "score", "sort_fields": ["pagesheetrank"],
            "sort_reverse": False, "sort_score_missing": 0.04}
    r = client.post(PROXY_URL, json=body)
    r.raise_for_status()
    refs = dict.fromkeys(h["_source"]["ref"] for h in r.json()["hits"]["hits"])
    return list(refs)[:10]


def proxy_all(gold: list, cache: Path, pause: float = 0.6) -> tuple:
    """({query: refs}, failed queries). A failing request is tried three times; answers are cached, failures not."""
    import httpx
    saved = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    failed = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30) as client:
        for g in gold:
            for attempt in range(1, 4):
                if g["query"] in saved:
                    break
                time.sleep(pause * attempt)
                try:
                    saved[g["query"]] = proxy_refs(g["query"], client)
                    cache.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
                except httpx.HTTPError as e:
                    print(f"proxy attempt {attempt} failed for #{g['id']}: {type(e).__name__}", file=sys.stderr)
            if g["query"] not in saved:
                failed.append(g["query"])
    return {g["query"]: saved.get(g["query"], []) for g in gold}, failed


def rank_of(refs: list, gold: list):
    for i, r in enumerate(refs, 1):
        if r in gold:
            return i
    return None


def report_text(gold, local, proxy, seconds, docs, failed=()) -> str:
    n = len(gold)
    lr = [rank_of(local[g["id"]], g["refs"]) for g in gold]
    pr = [rank_of(proxy[g["query"]], g["refs"]) for g in gold]
    ln, pn = sum(x is not None for x in lr) / n, sum(x is not None for x in pr) / n
    ms = sorted(seconds)
    out = ["# Keyword search over the whole library, against Sefaria's keyword search", "",
           f"{n} gold queries (eval/kw-gold.jsonl), each true ref checked against the scope text before any "
           "recall run. A query counts when one of its true refs is in the first 10 distinct refs (several are "
           "listed only where the same words stand in more than one place). Local: no filter, all "
           f"{docs:,} documents. Proxy: POST {PROXY_URL}, `naive_lemmatizer` for Hebrew and `exact` for English, "
           "slop 10, duplicates by text version removed.", "",
           f"recall@10 local: {ln:.2f} proxy: {pn:.2f}", "",
           f"- local rank 1: {sum(x == 1 for x in lr)}/{n}; proxy rank 1: {sum(x == 1 for x in pr)}/{n}",
           f"- local query time: median {ms[len(ms) // 2] * 1000:.0f} ms, max {ms[-1] * 1000:.0f} ms", "",
           f"- proxy requests that failed three times (counted as misses): {len(failed)}", "",
           "## By type", "", "| type | queries | local | proxy |", "|---|---|---|---|"]
    for t in dict.fromkeys(g["type"] for g in gold):
        idx = [i for i, g in enumerate(gold) if g["type"] == t]
        out.append(f"| {t} | {len(idx)} | {sum(lr[i] is not None for i in idx)} | "
                   f"{sum(pr[i] is not None for i in idx)} |")
    for title, ranks, got in (("Local misses", lr, lambda g: local[g["id"]]),
                              ("Proxy misses", pr, lambda g: proxy[g["query"]])):
        out += ["", f"## {title}", ""]
        missed = [g for g, r in zip(gold, ranks) if r is None]
        out += [f"- #{g['id']} `{g['query']}`: wanted {'; '.join(g['refs'])}; first results: "
                f"{'; '.join(got(g)[:3]) or 'none'}" for g in missed] or ["none"]
    out += ["", "## Every query", "", "| # | query | local rank | proxy rank |", "|---|---|---|---|"]
    out += [f"| {g['id']} | {g['query']} | {a or 'miss'} | {b or 'miss'} |" for g, a, b in zip(gold, lr, pr)]
    return "\n".join(out) + "\n"


def _eval(args) -> int:
    from index import keyword as kw
    gold = [json.loads(line) for line in GOLD.read_text(encoding="utf-8").splitlines() if line.strip()]
    searcher = kw.Searcher(args.build_dir)
    local, seconds = {}, []
    for g in gold:
        start = time.perf_counter()
        hits = searcher.search(g["query"], limit=10)
        seconds.append(time.perf_counter() - start)
        local[g["id"]] = [h["ref"] for h in hits]
    proxy, failed = proxy_all(gold, Path(args.build_dir or BUILD_DIR) / "kw-proxy.json")
    text = report_text(gold, local, proxy, seconds, searcher.searcher.num_docs, failed)
    REPORT.write_text(text, encoding="utf-8")
    print(next(line for line in text.splitlines() if line.startswith("recall@10")))
    print(f"report: {REPORT}")
    return 0


ACTIONS = {"build": _build, "refresh": _refresh, "parity": _parity, "eval": _eval}


def _run(args) -> int:
    action = ACTIONS.get(args.query)
    return action(args) if action else _search(args, args.query)


def register(subparsers) -> None:
    p = subparsers.add_parser("kw", help="keyword search over the whole library (also: build, refresh, parity, eval)")
    p.add_argument("query", help="a query, or one of: build, refresh, parity, eval")
    p.add_argument("--scope", action="append", help="one scope (repeatable for build and refresh)")
    p.add_argument("--work")
    p.add_argument("--category", help='for example "Talmud/Bavli"')
    p.add_argument("--kind", choices=["leaf", "node", "card"])
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.add_argument("--fresh", action="store_true", help="build: ignore a partly built index")
    p.add_argument("--data", help="data folder (default: SPI_DATA_DIR or data/)")
    p.add_argument("--build-dir", help="output folder (default: SPI_BUILD_DIR or build/)")
    p.set_defaults(func=_run)
