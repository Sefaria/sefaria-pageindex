"""other_works: the best passages in the other works by the author of one work. Found by the index alone, no model."""
from search.library import NotFound

PER_WORK = 3          # so that one long work does not hide the others
MAX_HITS = 12         # what one reader opens in a turn or two
POOL = 100            # hits of one query that are looked at


def other_works(lib, slug: str, queries: list) -> dict:
    """The hits of all queries, by reciprocal rank, at most PER_WORK of one work."""
    card = lib.cards.works[slug]
    author = card.get("author") or ""
    out = {"work": slug, "title": card["en_title"], "author": author, "other_works": 0, "hits": []}
    if not author:
        return dict(out, note="The library names no author for this work.")
    out["other_works"] = sum(c.get("author") == author for s, c in lib.cards.works.items() if s != slug)
    if not out["other_works"]:
        return dict(out, note="The library has no other work by this author.")
    if not any(q.strip() for q in queries):
        raise NotFound("other_works needs words to search for")
    scores, found = {}, {}
    for query in dict.fromkeys(queries):
        hits, _, _ = lib.searcher.page(query, POOL, author=author, not_work=slug, kind="leaf")
        for rank, hit in enumerate(hits):
            scores[hit["ref"]] = scores.get(hit["ref"], 0) + 1 / (60 + rank)
            found.setdefault(hit["ref"], hit)
    taken = {}
    for ref in sorted(scores, key=lambda r: -scores[r]):
        hit = found[ref]
        if taken.get(hit["work"], 0) < PER_WORK and len(out["hits"]) < MAX_HITS:
            taken[hit["work"]] = taken.get(hit["work"], 0) + 1
            out["hits"].append({"ref": ref, "he_ref": hit["he_ref"], "title": hit["title"], "sentence": hit["snippet"]})
    if not out["hits"]:
        out["note"] = "Nothing in the author's other works matches these words."
    return out
