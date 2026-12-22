"""Step 27: prove the entire library is searchable, from outside the search code.

Five checks against a running service (HTTP) and the files in data/. Fixed seeds, no model calls, at most 6
parallel requests, at most 3 processes to read data/. Nothing under data/ is written.

    uv run python scripts/accept.py --url http://localhost:8765 [--seed 1] [--report reports/acceptance.md]

Nothing is imported from search/ or index/: the text normaliser, the sampling and the walk are this script's own.
Shared with the repo: the paths (spi.paths), the o200k_base tokenizer that the corpus ratios were measured with, and
corpus.split's token estimate, which is only printed beside the real count.

Known-item rule. The phrase is 5 to 7 consecutive words of one line of a leaf that has at least 7 words, at least
3 of them outside the 300 most frequent words of the sampled leaves. It counts as found when the leaf's own ref is in
the top 10 of search_text, or when a leaf in the top 10 holds the same words in the same order (the phrase has
several true occurrences and one of them was returned). Both figures are printed.

Exit code 0 only when all five checks pass.
"""
import argparse
import collections
import hashlib
import heapq
import http.client
import json
import random
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import tiktoken

from corpus.split import est_text_tokens
from spi.paths import DATA_DIR

REPO = Path(__file__).resolve().parents[1]
GOLD = REPO / "eval" / "route-gold.jsonl"
NO_TEXT = REPO / "config" / "no-text.json"

THREADS = 6
PROCESSES = 3
PAGE_LIMIT = 4000                      # tokens of one page, counted with o200k_base on the response body
KNOWN_ALL, KNOWN_CATEGORY = 0.95, 0.90
ROUTE_SHARE = 0.85
LEAF_POOL = 800                        # random leaves kept for reach (200) and exact_text (420)
NODE_POOL = 400                        # random internal nodes kept for exact_text (80) and labels
LABEL_PAGES = 1500                     # random structure pages whose labels are read from the service
RISK_PAGES = 1500                      # structure pages of nodes whose label could come out empty
SECTION_TOKENS = 20000                 # sections larger than this are not sampled for exact_text
SOURCES = {"summary", "note", "snippet", "text"}

_LETTER = re.compile(r"[^\W\d_]")
_HEBREW_LETTER = re.compile("[א-ת]")
_WORD_HAS_LETTER = re.compile("[A-Za-zא-ת]")


def key(seed, *parts) -> int:
    """A stable random number for one item: sampling by the smallest keys does not depend on reading order."""
    return int.from_bytes(hashlib.blake2b("|".join(map(str, (seed, *parts))).encode(), digest_size=8).digest(), "big")


def plain(text: str) -> str:
    """This script's comparison form: no marks, no punctuation, lower case, single spaces."""
    t = unicodedata.normalize("NFKD", text.replace("־", " "))
    t = "".join(c for c in t if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")
    t = re.sub(r"[^\w\s]", "", t)
    return " ".join(t.lower().split())


def is_hebrew(line: str) -> bool:
    head = line[:240]                                  # enough to tell which language a line is in
    he = len(_HEBREW_LETTER.findall(head))
    return he > 0 and he * 2 > len(_LETTER.findall(head))


# ---------------------------------------------------------------- reading data/

class Keep:
    """The n items with the smallest keys."""

    def __init__(self, n):
        self.n, self.heap = n, []

    def add(self, k, item):
        if len(self.heap) < self.n:
            heapq.heappush(self.heap, (-k, item))
        elif -k > self.heap[0][0]:
            heapq.heapreplace(self.heap, (-k, item))

    def wants(self, k):
        return len(self.heap) < self.n or -k > self.heap[0][0]

    def items(self):
        return [(-k, v) for k, v in self.heap]


def tree_notes(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    stack = list(json.loads(path.read_text(encoding="utf-8")).get("structure", []))
    while stack:
        n = stack.pop()
        stack.extend(n.get("nodes", ()))
        kind = "summary" if (n.get("summary") or n.get("prefix_summary")) else "note" if n.get("note") else ""
        if kind:
            out[n.get("ref") or n.get("title")] = kind
    return out


def scan_chunk(job):
    """Read some works' scopes; return the chunk's samples and label counts. jobs: [(slug, scope, primary)]."""
    data, seed, scopes = job
    root = Path(data) / "scopes"
    leaves, nodes, pages = Keep(LEAF_POOL), Keep(NODE_POOL), Keep(LABEL_PAGES)
    risk = Keep(RISK_PAGES)
    best = {}                                   # work -> (key, leaf) of its known-item leaf
    short = collections.Counter()               # work -> leaves under 7 words
    with_letters = set()
    counts = collections.Counter()
    for work, slug, primary in scopes:
        side = root / f"{slug}.sidecar.jsonl"
        rows = [json.loads(x) for x in side.read_text(encoding="utf-8").split("\n") if x.strip()]
        md = (root / f"{slug}.md").read_text(encoding="utf-8").split("\n")
        notes = tree_notes(root / f"{slug}.tree.json")
        parent, stack = [], []
        for i, r in enumerate(rows):
            while stack and rows[stack[-1]]["level"] >= r["level"]:
                stack.pop()
            parent.append(stack[-1] if stack else None)
            stack.append(i)
        kids = collections.Counter(p for p in parent if p is not None)
        first_leaf = [None] * len(rows)         # the first leaf under each row
        has_text = [False] * len(rows)
        for i in range(len(rows) - 1, -1, -1):
            r = rows[i]
            if r["leaf"]:
                first_leaf[i] = i
                body = [x for x in md[r["line_start"]:r["line_end"]] if x.strip()]
                has_text[i] = any(_LETTER.search(x) for x in body)
                if has_text[i]:
                    with_letters.add(work)
                if primary and has_text[i]:
                    ref = r["ref"]
                    words = sum(len(x.split()) for x in body)
                    if words < 7 or not any(len(x.split()) >= 7 for x in body):
                        short[work] += 1
                    else:
                        k = key(seed, "known", ref)
                        if work not in best or k < best[work][0]:
                            best[work] = (k, {"ref": ref, "slug": slug, "lines": body})
                    k = key(seed, "leaf", ref)
                    if leaves.wants(k):
                        chain, p = [], parent[i]
                        while p is not None:
                            chain.append(rows[p]["ref"])
                            p = parent[p]
                        leaves.add(k, {"ref": ref, "slug": slug, "work": work, "chain": chain[::-1],
                                       "text": "\n".join(md[r["line_start"]:r["line_end"]]).strip()})
            p = parent[i]
            if p is not None:
                first_leaf[p] = first_leaf[i] if first_leaf[i] is not None else first_leaf[p]
                has_text[p] = has_text[p] or has_text[i]
        for i, r in enumerate(rows):
            if not has_text[i]:
                counts["no_text"] += 1
                continue
            counts["with_text"] += 1
            note = notes.get(r["ref"])
            if note:
                counts[note] += 1
                continue
            counts["own_text"] += 1
            leaf = rows[first_leaf[i]] if first_leaf[i] is not None else r
            firsts = ["", ""]                            # the leaf's first Hebrew line and first other line
            for x in md[leaf["line_start"]:leaf["line_end"]]:
                if x.strip() and not x.startswith("#"):
                    at = 0 if is_hebrew(x) else 1
                    firsts[at] = firsts[at] or x
                    if all(firsts):
                        break
            if parent[i] is not None and all(len(_LETTER.findall(x)) < 12 for x in firsts):
                counts["risky"] += 1
                k = key(seed, "risk", slug, r["ref"])
                risk.add(k, (slug, rows[parent[i]]["ref"], r["ref"]))
        for i, r in enumerate(rows):
            if not kids[i]:
                continue
            counts["parents"] += 1
            k = key(seed, "page", slug, r["ref"])
            if pages.wants(k):
                pages.add(k, (slug, r["ref"], (kids[i] + 59) // 60))
            if primary and i and has_text[i]:
                k = key(seed, "node", slug, r["ref"])
                if nodes.wants(k):
                    end = r["line_end"]
                    if r.get("tok_est", 0) <= SECTION_TOKENS:
                        nodes.add(k, {"ref": r["ref"], "slug": slug,
                                      "text": "\n".join(md[r["line_start"] - 1:end]).strip()})
    return leaves.items(), nodes.items(), pages.items(), risk.items(), best, short, with_letters, counts


class Catalogue:
    def __init__(self, data: Path):
        self.works, self.scopes = {}, {}
        with open(data / "cards.jsonl", encoding="utf-8") as f:
            for line in f:
                c = json.loads(line)
                if c["level"] == "work":
                    self.works[c["slug"]] = c
                elif c["level"] == "sub-scope":
                    self.scopes[c["slug"]] = c
        self.of_work = collections.defaultdict(list)
        for slug, c in self.scopes.items():
            self.of_work[c["work"].split(":", 1)[1]].append(slug)

    def primary(self, work: str) -> list:
        for layout in ("default", "by-perek"):
            chosen = [s for s in self.of_work[work] if self.scopes[s].get("layout", "default") == layout]
            if chosen:
                return chosen
        return self.of_work[work]

    def category(self, work: str) -> str:
        return (self.works[work].get("category_path") or ["?"])[0]


def scan(data: Path, cat: Catalogue, seed: int):
    jobs = []
    for work in sorted(cat.works):
        primary = set(cat.primary(work))
        jobs += [(work, s, s in primary) for s in cat.of_work[work]]
    size = {s: (data / "scopes" / f"{s}.md").stat().st_size for _, s, _ in jobs}
    chunks = [[] for _ in range(240)]
    load = [(0, i) for i in range(len(chunks))]
    # a whole work stays in one chunk, so its one known-item leaf is chosen once
    by_work = collections.defaultdict(list)
    for j in jobs:
        by_work[j[0]].append(j)
    for work in sorted(by_work, key=lambda w: (-sum(size[s] for _, s, _ in by_work[w]), w)):
        total, i = heapq.heappop(load)
        chunks[i] += by_work[work]
        heapq.heappush(load, (total + sum(size[s] for _, s, _ in by_work[work]), i))
    leaves, nodes, pages, risk = Keep(LEAF_POOL), Keep(NODE_POOL), Keep(LABEL_PAGES), Keep(RISK_PAGES)
    best, short, with_letters, counts = {}, collections.Counter(), set(), collections.Counter()
    with ProcessPoolExecutor(PROCESSES) as ex:
        for l, n, p, r, b, s, w, c in ex.map(scan_chunk, [(str(data), seed, ch) for ch in chunks if ch]):
            for keep, got in ((leaves, l), (nodes, n), (pages, p), (risk, r)):
                for k, item in got:
                    keep.add(k, item)
            best.update(b)
            short.update(s)
            with_letters |= w
            counts.update(c)
    ordered = lambda keep: [v for _, v in sorted(keep.items(), key=lambda t: t[0])]
    return {"leaves": ordered(leaves), "nodes": ordered(nodes), "pages": ordered(pages), "risk": ordered(risk),
            "best": {w: v[1] for w, v in best.items()}, "short": short, "with_letters": with_letters,
            "counts": counts}


# ---------------------------------------------------------------- the service

class Service:
    def __init__(self, url: str):
        u = urllib.parse.urlparse(url)
        self.host, self.port = u.hostname, u.port
        self.local = threading.local()
        self.errors = []

    def get(self, tool: str, **params):
        """(parsed JSON, body text). A failed request is recorded and returns ({}, "")."""
        path = f"/{tool}?{urllib.parse.urlencode({k: v for k, v in params.items() if v != ''}, doseq=True)}"
        for attempt in (1, 2):
            con = getattr(self.local, "con", None)
            if con is None:
                con = self.local.con = http.client.HTTPConnection(self.host, self.port, timeout=120)
            try:
                con.request("GET", path, headers={"User-Agent": "spi-accept"})
                res = con.getresponse()
                body = res.read().decode("utf-8", "replace")
                if res.status != 200:
                    self.errors.append(f"HTTP {res.status} {tool} {params}: {body[:200]}")
                    return {}, ""
                return json.loads(body), body
            except (OSError, http.client.HTTPException, ValueError) as e:
                con.close()
                self.local.con = None
                if attempt == 2:
                    self.errors.append(f"{type(e).__name__} {tool} {params}: {e}")
        return {}, ""


def pmap(fn, items):
    with ThreadPoolExecutor(THREADS) as ex:
        return list(ex.map(fn, items))


def estimate(body: str) -> int:
    """The same page under the chars-per-token ratios of reports/hebrew-tokens.md, for comparison."""
    he = "".join(re.findall("[\u0590-\u05ff]+", body))
    return int(est_text_tokens(he, re.sub("[\u0590-\u05ff]+", "", body))) + 1


class Tokens:
    def __init__(self):
        self.enc = tiktoken.get_encoding("o200k_base")

    def __call__(self, text: str) -> int:
        return len(self.enc.encode(text, disallowed_special=()))


# ---------------------------------------------------------------- 1. labels

def check_labels(svc, scan_, tokens, seed):
    counts = scan_["counts"]
    total = counts["with_text"]
    wanted = [(slug, node, None, 1 + key(seed, "which", slug, node) % n) for slug, node, n in scan_["pages"]]
    risk = [(slug, node, child, 1) for slug, node, child in scan_["risk"]]

    def read(item):
        slug, node, child, page = item
        d, body = svc.get("get_structure", scope=slug, node=node, page=page)
        # for a risky node, turn pages until it shows up
        while child and d and not any(c["ref"] == child for c in d["children"]) and page < d["pages"]:
            page += 1
            d, body = svc.get("get_structure", scope=slug, node=node, page=page)
        return item, d, tokens(body)

    shown, bad, big, sources, empty = 0, [], [], collections.Counter(), []
    missing_risky = []
    for (slug, node, child, page), d, n in pmap(read, wanted + risk):
        if not d or d.get("not_found"):
            bad.append(f"{slug} / {node}: no page ({d.get('error', 'request failed')})")
            continue
        if n > PAGE_LIMIT:
            big.append((n, slug, node, d["page"]))
        if child and not any(c["ref"] == child for c in d["children"]):
            missing_risky.append(f"{slug} / {node}: child {child} not listed")
        for c in d["children"]:
            if child and c["ref"] != child:
                continue
            shown += 1
            if not c.get("label", "").strip() or c.get("label_source") not in SOURCES:
                empty.append((slug, c["ref"], c.get("label", ""), c.get("label_source")))
            else:
                sources[c["label_source"]] += 1
    def has_letters(item):
        d, _ = svc.get("get_content", ref=item[1])
        return bool(_LETTER.search(re.sub(r"(?m)^#.*$", "", d.get("text", ""))))

    textless = [e for e, has in zip(empty, pmap(has_letters, empty)) if not has]
    bad += [f"{slug} / {ref}: label {label!r} source {source!r}"
            for slug, ref, label, source in empty if (slug, ref, label, source) not in textless]
    bad += missing_risky
    lines = [f"labels: nodes with text {total} (without letters {counts['no_text']}); in data: summary "
             f"{counts['summary'] / total:.1%}, note {counts['note'] / total:.1%}, own text only "
             f"{counts['own_text'] / total:.1%}",
             f"labels: read from the service {shown} children on {len(wanted)} random pages and {len(risk)} of "
             f"{counts['risky']} nodes at risk of an empty label: " +
             ", ".join(f"{s} {sources[s] / max(1, shown):.1%}" for s in ("summary", "note", "snippet", "text")),
             f"labels: labelled nothing although the passage has letters: {len(bad)} (another {len(textless)} "
             f"empty labels are on passages without letters); sampled pages over {PAGE_LIMIT} tokens {len(big)} of "
             f"{len(wanted) + len(risk)} (largest {max((b[0] for b in big), default=0)})"]
    fails = bad[:15]
    return not bad, lines, fails, big


# ---------------------------------------------------------------- 2. known item

def choose_phrases(cat, scan_, seed, works):
    best = scan_["best"]
    freq = collections.Counter(w for v in best.values() for line in v["lines"] for w in plain(line).split())
    common = {w for w, _ in freq.most_common(300)}
    out = []
    for i, work in enumerate(sorted(w for w in works if w in best)):
        leaf = best[work]
        rng = random.Random(key(seed, "phrase", leaf["ref"]))
        lines = [x for x in leaf["lines"] if len(x.split()) >= 7]
        hebrew, other = [x for x in lines if is_hebrew(x)], [x for x in lines if not is_hebrew(x)]
        first, second = (hebrew, other) if i % 2 == 0 else (other, hebrew)
        line = rng.choice(first or second)
        words = line.split()
        size = rng.randint(5, 7)
        starts = list(range(len(words) - size + 1))
        rng.shuffle(starts)

        def weight(at):
            return sum(1 for w in words[at:at + size]
                       if _WORD_HAS_LETTER.search(w) and plain(w) not in common)

        at = next((s for s in starts if weight(s) >= 3), None)
        if at is None:
            at = max(starts, key=weight)
        out.append({"work": work, "category": cat.category(work), "ref": leaf["ref"],
                    "lang": "he" if is_hebrew(line) else "en", "phrase": " ".join(words[at:at + size]),
                    "weak": weight(at) < 3})
    return out


def check_known(svc, items):
    def whole_text(ref):
        d, _ = svc.get("get_content", ref=ref)
        text = d.get("text", "")
        for part in range(2, d.get("parts", 1) + 1):
            text += "\n" + svc.get("get_content", ref=ref, part=part)[0].get("text", "")
        return text

    def one(item):
        d, _ = svc.get("search_text", q=item["phrase"], limit=10)
        hits = d.get("hits", [])
        rank = next((i + 1 for i, h in enumerate(hits) if h["ref"] == item["ref"]), 0)
        twin = ""
        if not rank:
            needle = f" {plain(item['phrase'])} "
            for h in hits:
                if h["kind"] == "leaf" and needle in f" {plain(whole_text(h['ref']))} ":
                    twin = h["ref"]
                    break
        return dict(item, rank=rank, twin=twin, top=[h["ref"] for h in hits[:3]])

    started = time.time()
    res = pmap(one, items)
    by = collections.defaultdict(list)
    for r in res:
        by[r["category"]].append(r)
    found = lambda rs: sum(1 for r in rs if r["rank"] or r["twin"])
    exact = lambda rs: sum(1 for r in rs if r["rank"])
    overall = found(res) / max(1, len(res))
    ok = overall >= KNOWN_ALL
    lines = [f"known_item: {len(res)} works, top 10 {overall:.1%} (own ref {exact(res) / len(res):.1%}, rank 1 "
             f"{sum(1 for r in res if r['rank'] == 1) / len(res):.1%}); need {KNOWN_ALL:.0%} overall, "
             f"{KNOWN_CATEGORY:.0%} per category ({time.time() - started:.0f}s)"]
    table = []
    for name, rs in sorted(by.items(), key=lambda t: -len(t[1])):
        share = found(rs) / len(rs)
        ok &= share >= KNOWN_CATEGORY
        table.append((name, len(rs), share, exact(rs) / len(rs)))
        lines.append(f"known_item:   {name:<16} {len(rs):>5} works  {share:6.1%}  own ref {exact(rs) / len(rs):6.1%}"
                     f"{'' if share >= KNOWN_CATEGORY else '  BELOW'}")
    for lang in ("he", "en"):
        rs = [r for r in res if r["lang"] == lang]
        lines.append(f"known_item:   phrases in {lang}: {len(rs)}, {found(rs) / max(1, len(rs)):.1%}")
    misses = [r for r in res if not r["rank"] and not r["twin"]]
    rng = random.Random(7)
    fails = [f"{r['ref']} | {r['lang']} | {r['phrase']} | got {r['top']}"
             for r in rng.sample(misses, min(15, len(misses)))]
    return ok, lines, fails, res


# ---------------------------------------------------------------- 3. routing

def check_routing(svc, gold, known_slugs):
    def one(q):
        d, body = svc.get("route", queries=q["queries"])
        got = [c["scope"] for c in d.get("scopes", [])]
        rank = next((i + 1 for i, s in enumerate(got) if s in q["scopes"]), 0)
        return dict(q, rank=rank, got=got)

    unknown = [s for q in gold for s in q["scopes"] if s not in known_slugs]
    res = pmap(one, gold)
    share = sum(1 for r in res if r["rank"]) / max(1, len(res))
    ok = share >= ROUTE_SHARE and not unknown and len(res) >= 60
    lines = [f"routing: {sum(1 for r in res if r['rank'])} of {len(res)} questions have a right scope among the "
             f"candidates ({share:.1%}; need {ROUTE_SHARE:.0%}); in the first 8: "
             f"{sum(1 for r in res if 0 < r['rank'] <= 8)}"]
    by = collections.defaultdict(list)
    for r in res:
        by[r["category"]].append(r)
    for name, rs in by.items():
        lines.append(f"routing:   {name:<16} {sum(1 for r in rs if r['rank'])}/{len(rs)}")
    for lang in ("he", "en"):
        rs = [r for r in res if r["lang"] == lang]
        lines.append(f"routing:   questions in {lang}: {sum(1 for r in rs if r['rank'])}/{len(rs)}")
    if unknown:
        lines.append(f"routing: gold scopes that do not exist: {unknown}")
    fails = [f"{r['id']} {r['question']} | right {r['scopes'][:3]} | got {r['got'][:6]}" for r in res
             if not r["rank"]]
    return ok, lines, fails, res


# ---------------------------------------------------------------- 4. reach

def check_reach(svc, cat, leaves, tokens):
    cache, lock = {}, threading.Lock()

    def page(tool, **params):
        k = (tool, tuple(sorted(params.items())))
        with lock:
            if k in cache:
                return cache[k]
        d, body = svc.get(tool, **params)
        value = (d, tokens(body), estimate(body))
        with lock:
            cache[k] = value
        return value

    def pages(tool, **params):
        n = 1
        while True:
            d = page(tool, page=n, **params)[0]
            if not d or d.get("not_found"):
                return
            yield d
            if n >= d.get("pages", 1):
                return
            n += 1

    def walk(leaf):
        """None when reached, else why not."""
        path = cat.works[leaf["work"]].get("category_path") or []
        here, scope = "", None
        for _ in range(len(path) + 2):
            step = None
            for d in pages("list_scopes", category=here):
                for item in d["items"]:
                    if item.get("work") == leaf["work"]:
                        step = item
                        break
                    name = item.get("category")
                    if name and path[:len(name.split("/"))] == name.split("/"):
                        step = item
                        break
                if step:
                    break
            if step is None:
                return f"not listed under category {here!r}"
            if "work" in step:
                break
            here = step["category"]
        else:
            return "the category tree does not end"
        if "scope" in step:
            scope = step["scope"]
        else:
            for d in pages("list_scopes", work=leaf["work"]):
                if any(item["scope"] == leaf["slug"] for item in d["items"]):
                    scope = leaf["slug"]
                    break
        if scope != leaf["slug"]:
            return f"scope {leaf['slug']} not listed for the work (got {scope})"
        targets = leaf["chain"][1:] + [leaf["ref"]]          # the chain starts with the scope's root
        node = ""
        for target in targets:
            for d in pages("get_structure", scope=scope, node=node):
                if any(c["ref"] == target for c in d["children"]):
                    break
            else:
                return f"{target!r} is not a child of {node or 'the root'!r}"
            node = target
        return None

    res = pmap(walk, leaves)
    reached = sum(1 for r in res if r is None)
    big = sorted(((n, k) for k, (_, n, _e) in cache.items() if n > PAGE_LIMIT), reverse=True)
    sizes = sorted(v[1] for v in cache.values())
    estimated = sum(1 for v in cache.values() if v[2] > PAGE_LIMIT)
    ok = reached == len(leaves) and not big
    lines = [f"reach: {reached} of {len(leaves)} random leaves reached from the root; {len(cache)} pages read, "
             f"median {sizes[len(sizes) // 2]} tokens, largest {sizes[-1]}, over {PAGE_LIMIT}: {len(big)} "
             f"(by the corpus chars-per-token estimate: {estimated}, largest "
             f"{max(v[2] for v in cache.values())})"]
    by_tool = collections.Counter(k[0] for _, k in big)
    if big:
        lines.append(f"reach: pages over the limit by tool: {dict(by_tool)}")
    fails = [f"{leaf['ref']} ({leaf['slug']}): {why}" for leaf, why in zip(leaves, res) if why][:10]
    fails += [f"{n} tokens: {k[0]} {dict(k[1])}" for n, k in big[:10]]
    return ok, lines, fails


# ---------------------------------------------------------------- 5. exact text

def invented_refs(cat, data, leaves, seed, n=100):
    """Refs that do not exist: real ones with a number pushed past the end, and made-up titles."""
    out = ["Sefer HaBedayot HaNeelamot 3:4", "The Book of Invented Sayings 12", "ספר הבדיות הנעלמות ד:ה",
           "Genesis 99:1", "Berakhot 200a:1", "בראשית צט:א", "Mishnah Berakhot 40:1", "Psalms 500:2"]
    rng = random.Random(key(seed, "invented"))
    real = {}
    pool = list(leaves)
    rng.shuffle(pool)
    for leaf in pool:
        if len(out) >= n:
            break
        m = re.match(r"^(.*?) (\d+)([ab]?)((?::\d+)*)$", leaf["ref"])
        if not m:
            continue
        if leaf["work"] not in real:
            refs = set()
            for slug in cat.of_work[leaf["work"]]:
                with open(data / "scopes" / f"{slug}.sidecar.jsonl", encoding="utf-8") as f:
                    refs.update(json.loads(x)["ref"] for x in f if x.strip())
            real[leaf["work"]] = refs
        head, num, side, rest = m.groups()
        parts = rest.split(":")[1:]
        if parts and rng.random() < 0.5:
            parts[-1] = str(int(parts[-1]) + 5000)
        else:
            num = str(int(num) + 5000)
        fake = f"{head} {num}{side}" + "".join(f":{p}" for p in parts)
        if fake not in real[leaf["work"]] and fake not in out:
            out.append(fake)
    return out


def check_exact(svc, cat, data, scan_, seed):
    nodes = scan_["nodes"][:80]
    leaves = scan_["leaves"][200:200 + 500 - len(nodes)]           # not the leaves that reach walked
    items = [dict(x, leaf=True) for x in leaves] + [dict(x, leaf=False) for x in nodes]

    def one(item):
        d, _ = svc.get("get_content", ref=item["ref"])
        if "text" not in d:
            return item, False, f"no text: {d.get('error') or d.get('note') or d}", 1
        texts = [d["text"]]
        for part in range(2, d.get("parts", 1) + 1):
            texts.append(svc.get("get_content", ref=item["ref"], part=part)[0].get("text", ""))
        got, want = "\n\n".join(texts).strip(), item["text"]
        if not item["leaf"]:           # a section's own heading line may or may not be part of its text
            got, want = (re.sub(r"\A#+ [^\n]*\n+", "", t) for t in (got, want))
        same = got == want if len(texts) == 1 else got.split() == want.split()
        why = ""
        if not same:
            at = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
            why = f"{len(got)} chars against {len(want)}, first difference at {at}: {got[at:at + 60]!r} " \
                  f"instead of {want[at:at + 60]!r}"
        return item, same, why, len(texts)

    res = pmap(one, items)
    fakes = invented_refs(cat, data, scan_["leaves"], seed)

    def fake(ref):
        d, _ = svc.get("get_content", ref=ref)
        return ref, bool(d.get("not_found")), d

    fres = pmap(fake, fakes)
    good = sum(1 for r in res if r[1])
    refused = sum(1 for r in fres if r[1])
    parted = sum(1 for r in res if r[3] > 1)
    ok = good == len(res) == 500 and refused == len(fres)
    lines = [f"exact_text: {good} of {len(res)} refs return their markdown text ({len(leaves)} leaves, "
             f"{len(nodes)} sections, {parted} in parts, compared word for word); {refused} of {len(fres)} "
             f"invented refs return not_found"]
    fails = [f"{item['ref']}: {why}" for item, same, why, _ in res if not same][:10]
    fails += [f"invented {ref!r} answered {d.get('ref')!r}" for ref, ok_, d in fres if not ok_][:10]
    return ok, lines, fails


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--report", help="also write the output as a markdown file")
    args = ap.parse_args()
    started = time.time()
    data = Path(DATA_DIR)
    cat = Catalogue(data)
    svc = Service(args.url)
    tokens = Tokens()
    output = []

    def say(line):
        output.append(line)
        print(line, flush=True)

    empty = {e["title"] for e in json.loads(NO_TEXT.read_text(encoding="utf-8"))["empty"]}
    scan_ = scan(data, cat, args.seed)
    works = [w for w, c in cat.works.items() if c["en_title"] not in empty]
    unexplained = sorted(w for w in works if w not in scan_["with_letters"])
    nothing_long = sorted(w for w in works if w not in scan_["best"])
    say(f"accept: {len(cat.works)} works, {len(empty)} listed as having no text, {len(works)} with text; "
        f"data read in {time.time() - started:.0f}s")
    say(f"accept: works with no leaf of 7 words on one line (not searched by phrase): {len(nothing_long)}, of "
        f"which with no letters at all: {len(unexplained)} {unexplained[:5]}; leaves under 7 words skipped: "
        f"{sum(scan_['short'].values())}")

    results = {}

    def run(name, fn):
        t = time.time()
        ok, lines, fails, *extra = fn()
        for line in lines:
            say(line)
        for line in fails:
            say(f"{name}: example: {line}")
        say(f"{name}: {'PASS' if ok else 'FAIL'} ({time.time() - t:.0f}s)")
        results[name] = ok
        return extra

    big = run("labels", lambda: check_labels(svc, scan_, tokens, args.seed))
    run("known_item", lambda: check_known(svc, choose_phrases(cat, scan_, args.seed, works)))
    gold = [json.loads(x) for x in GOLD.read_text(encoding="utf-8").split("\n") if x.strip()]
    run("routing", lambda: check_routing(svc, gold, set(cat.scopes)))
    run("reach", lambda: check_reach(svc, cat, scan_["leaves"][:200], tokens))
    run("exact_text", lambda: check_exact(svc, cat, data, scan_, args.seed))
    if svc.errors:
        say(f"accept: {len(svc.errors)} requests failed, for example: {svc.errors[:5]}")
    passed = sum(results.values())
    say(f"accept: total {time.time() - started:.0f}s, seed {args.seed}")
    say(f"accept: {passed} passed {len(results) - passed} failed")
    if args.report:
        Path(args.report).write_text("# Acceptance: is the entire library searchable? (step 27)\n\n```\n"
                                     + "\n".join(output) + "\n```\n", encoding="utf-8")
    return 0 if passed == len(results) == 5 and not svc.errors else 1


if __name__ == "__main__":
    sys.exit(main())
