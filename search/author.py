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


def other_works(lib, slug: str, queries: list) -> dict:
    """The hits of all queries, by reciprocal rank, at most PER_BOOK of one book."""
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
    scores, found = {}, {}
    for query in queries:
        hits, _, _ = lib.searcher.page(query, POOL, author=sorted(set(others)), not_work=slug, kind="leaf")
        for rank, hit in enumerate(hits):
            scores[hit["ref"]] = scores.get(hit["ref"], 0) + 1 / (60 + rank)
            found.setdefault(hit["ref"], hit)
    taken = {}
    for ref in sorted(scores, key=lambda r: -scores[r]):
        hit = found[ref]
        book = _book(lib.cards.works[hit["work"]]["en_title"]) if hit["work"] in lib.cards.works else hit["work"]
        if taken.get(book, 0) < PER_BOOK and len(out["hits"]) < MAX_HITS:
            taken[book] = taken.get(book, 0) + 1
            out["hits"].append({"ref": ref, "he_ref": hit["he_ref"], "title": hit["title"], "sentence": hit["snippet"]})
    if not out["hits"]:
        out["note"] = "Nothing in the author's other works matches these words."
    return out
