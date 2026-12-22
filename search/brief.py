"""brief: one model-free call that gives a lead what code can find before any reading."""
from search.fuse import rrf
from search.library import NotFound

ROUTED = 8                  # scope cards (D3)
HITS = 10
LINKS = 8


def brief(library, refs, router, question: str, queries: list = None) -> dict:
    queries = list(dict.fromkeys(q.strip() for q in [question] + list(queries or []) if q and q.strip()))[:6]
    routed = router.route(queries, limit=ROUTED)
    hits, rankings = {}, []
    for q in queries:
        found = library.searcher.search(q, limit=HITS)
        found = [h for h in found if h["kind"] != "card"]
        rankings.append([h["ref"] for h in found])
        for h in found:
            hits.setdefault(h["ref"], h)
    top = [{"ref": r, "he_ref": hits[r]["he_ref"], "scope": hits[r]["scope"], "sentence": hits[r]["snippet"][:200]}
           for r, _ in rrf(rankings)[:HITS]]
    named = routed.get("refs", [])
    linked = []
    for n in named[:2]:
        linked += [{"from": n["ref"], "ref": x["ref"], "type": x["type"], "work": x["text"]}
                   for x in router._links(n["ref"]) if x["type"] == "commentary"][:LINKS]
    passages = list(dict.fromkeys([n["ref"] for n in named] + [h["ref"] for h in top]))[:8]
    out = {"question": question, "refs": named, "hits": top, "links": linked, "scopes": routed["scopes"],
           "open": passages,
           "next": "Read the refs in `open` with get_content, or browse a scope with get_structure."}
    return out
