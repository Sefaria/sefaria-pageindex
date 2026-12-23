"""other_works: the best passages in the other works by the author of one work. Found by the index alone, no model."""
from index import keyword as kw
from search.library import NotFound

PER_BOOK = 3          # so that one long book does not hide the others
MAX_HITS = 12         # what one reader opens in a turn or two
POOL = 100            # hits of one query that are looked at
MAX_QUERIES = 6
QUERY_CHARS = 400


def _names(author: str) -> set:
    return {name.strip() for name in (author or "").split(";") if name.strip()}


def _book(title: str) -> str:
    """The sections of a split book are works of their own here: "Mishneh Torah, Sabbath" is Mishneh Torah."""
    return title.split(",")[0]


def _search(lib, queries: list, authors: list, skip: list) -> list:
    """The hits of all queries, by reciprocal rank."""
    scores, found = {}, {}
    for query in queries:
        hits, _, _ = lib.searcher.page(query, POOL, author=authors, not_work=skip, kind="leaf")
        for rank, hit in enumerate(hits):
            scores[hit["ref"]] = scores.get(hit["ref"], 0) + 1 / (60 + rank)
            found.setdefault(hit["ref"], hit)
    return [found[ref] for ref in sorted(scores, key=lambda r: -scores[r])]


def other_works(lib, slug: str, queries: list) -> dict:
    """At most MAX_HITS passages, spread over the author's books: PER_BOOK of each before any book gets more."""
    queries = [q for q in dict.fromkeys(q.strip()[:QUERY_CHARS] for q in queries) if any(kw._q_terms(q))][:MAX_QUERIES]
    if not queries:
        raise NotFound("other_works needs words to search for")
    card = lib.cards.works[slug]
    names = _names(card.get("author"))
    out = {"work": slug, "title": card["en_title"], "author": card.get("author") or "", "other_works": 0, "hits": []}
    if not names:
        return dict(out, note="The library names no author for this work.")
    others = [c["author"] for s, c in lib.cards.works.items() if s != slug and names & _names(c.get("author"))]
    out["other_works"] = len(others)
    if not others:
        return dict(out, note="The library has no other work by this author.")
    works = lib.cards.works

    def book(hit):
        return _book(works[hit["work"]]["en_title"]) if hit["work"] in works else hit["work"]

    authors, skip = sorted(set(others)), [slug]
    ranked = _search(lib, queries, authors, skip)
    books = {book(h) for h in ranked}
    if len(ranked) >= POOL:                 # a very long book can fill the pool: look once more without what came up
        skip += [s for s, c in works.items() if names & _names(c.get("author")) and _book(c["en_title"]) in books]
        ranked += _search(lib, queries, authors, skip)
    first, rest, taken = [], [], {}
    for hit in ranked:
        taken[book(hit)] = taken.get(book(hit), 0) + 1
        (first if taken[book(hit)] <= PER_BOOK else rest).append(hit)
    # every book its places first, then the next best, best first within each
    out["hits"] = [{"ref": h["ref"], "he_ref": h["he_ref"], "title": h["title"], "sentence": h["snippet"]}
                   for h in (first + rest)[:MAX_HITS]]
    if not out["hits"]:
        out["note"] = "Nothing in the author's other works matches these words."
    return out
