"""route: from several queries to at most 30 candidate scopes, each with the sentence that put it there.

Refs, titles and authors are read by code. Then every query searches leaves, nodes and cards; a scope is scored by
its three best leaf hits; base texts that the best hits comment on, and commentaries on the best base-text hits,
are taken from the link graph. The rankings are fused by reciprocal rank.
"""
from index import keyword as kw
from index import links
from search.fuse import rrf
from search.library import NotFound, snippet_label, split_range
from search.refs import key

MAX_SCOPES = 30
MAX_QUERIES = 8
PER_WORK = 2
LEAF_HITS, NODE_HITS, CARD_HITS = 120, 40, 30
LINK_SEEDS = 30                      # best leaf hits whose links are read
BASE_SEEDS = 4                       # best base-text hits whose commentaries are read
LINK_ROWS = 150
SENTENCE = 180


class Router:
    def __init__(self, library, refs):
        self.lib, self.refs = library, refs

    def _canon(self, scope: str):
        """The candidate scope a search hit counts for, or None (category cards, split works' cards)."""
        cards = self.lib.cards
        if scope.startswith("work:"):
            primary = cards.primary(scope[5:])
            return primary[0] if len(primary) == 1 else None
        return cards.merged(scope) if scope in cards.scopes else None

    def _ranked(self, hits: list, info: dict, why: str, best: int = 1) -> list:
        """Scopes of one hit list, scored by their `best` highest hits; remembers each scope's strongest hit."""
        scores = {}
        for h in hits:
            scope = self._canon(h["scope"])
            if scope is None:
                continue
            got = scores.setdefault(scope, [])
            if len(got) < best:
                got.append(h["score"])
            self._note(info, scope, h, why)
        return sorted(scores, key=lambda s: (-sum(scores[s]), s))

    def _note(self, info: dict, scope: str, hit: dict, why: str) -> None:
        entry = info.setdefault(scope, {"why": {}, "hits": []})
        entry["why"][why] = None
        entry["hits"].append(({"ref": 0, "leaf": 1, "title": 1, "author": 1, "node": 2, "card": 3, "linked": 4}[why], hit))

    # ------------------------------------------------------------ the link graph

    def _is_base(self, title: str) -> bool:
        slug = self.lib.cards.by_title.get(title)
        return bool(slug) and kw.prior_of(self.lib.cards.works[slug].get("category_path")) > 1.0

    def _links(self, ref: str) -> list:
        try:
            return links.lookup(ref, db_path=self.lib.build / "links.sqlite", limit=LINK_ROWS)
        except FileNotFoundError:
            return []

    def _linked(self, seeds: list, info: dict) -> tuple:
        """(base-text scopes, commentary scopes), each voted for by the links of the best hits."""
        base_votes, comm_votes, seen_base = {}, {}, 0
        for rank, h in enumerate(seeds[:LINK_SEEDS]):
            if not links.parse_ref(h["ref"]):
                continue
            from_base = self._is_base(h["title"])
            if from_base:
                seen_base += 1
                if seen_base > BASE_SEEDS:
                    continue
            for row in self._links(h["ref"]):
                commentary = row["type"] == "commentary"
                weight = (1.0 if commentary else 0.3) / (rank + 3)
                if not from_base and self._is_base(row["text"]):
                    votes = base_votes
                elif from_base and commentary and not self._is_base(row["text"]):
                    votes = comm_votes
                else:
                    continue
                v = votes.setdefault((row["text"], row["ref"]), [0.0, h["ref"]])
                v[0] += weight
        return self._vote(base_votes, info), self._vote(comm_votes, info)

    def _vote(self, votes: dict, info: dict) -> list:
        by_work = {}
        for (work, ref), (score, source) in votes.items():
            entry = by_work.setdefault(work, {})
            start = split_range(ref)[0] or ref
            entry[start] = entry.get(start, 0.0) + score
        best = sorted(((sum(sorted(refs.values())[-3:]), work, max(refs, key=refs.get))
                       for work, refs in by_work.items()), key=lambda t: (-t[0], t[1]))[:25]
        scores = {}
        for score, _, ref in best:
            for doc in self.lib.locate(ref)[:1]:
                scope = self._canon(doc["scope"])
                if scope and scope not in scores:
                    scores[scope] = score
                    self._note(info, scope, {"ref": ref, "he_ref": doc["he_ref"], "snippet": ""}, "linked")
        return list(scores)

    # ------------------------------------------------------------ route

    def _mentions(self, queries: list) -> tuple:
        refs_, works, authors, bases = {}, {}, {}, {}
        for q in queries:
            for m in self.refs.mentions(q):
                if m["type"] == "ref":
                    refs_.setdefault(m["start"], m)
                    bases[m["work"]] = None
                elif m["type"] == "work":
                    if m["rank"] > 2:          # a part name standing alone: the passages speak for it
                        continue
                    for w in m["works"]:
                        works.setdefault(w, m["matched"])
                        bases[w] = None
                else:
                    for name in m["names"]:
                        authors.setdefault(name, m["matched"])
        # a commentator and a book named apart ("Rashi ... Genesis") mean that commentary
        for matched in authors.values():
            for slug in list(bases)[:4]:
                card = self.lib.cards.works.get(slug)
                if not card:
                    continue
                for canon, work, _, rank in self.refs.titles(key(f"{matched} on {card['en_title']}"))[:2]:
                    if rank <= 1 and work:
                        works.setdefault(work, canon)
        return list(refs_.values()), works, authors

    def route(self, queries: list, limit: int = MAX_SCOPES) -> dict:
        queries = list(dict.fromkeys(q.strip()[:400] for q in queries if q and q.strip()))[:MAX_QUERIES]
        limit = max(1, min(limit, MAX_SCOPES))
        searcher = self.lib.searcher
        refs_, works, authors = self._mentions(queries)
        info, rankings, pinned, seeds = {}, [], {}, {}

        for m in refs_[:6]:
            scope = self._canon(m["scope"])
            if scope:
                pinned[scope] = None
                self._note(info, scope, {"ref": m["ref"], "he_ref": m["he_ref"], "snippet": ""}, "ref")
        for work, matched in list(works.items())[:5]:
            primary = self.lib.cards.primary(work)
            named = len(key(matched).split()) > 1          # one word is often just a word ("הלל")
            if named and len(primary) == 1 and len(pinned) < 6:
                pinned[primary[0]] = None
            for q in queries:
                hits = searcher.search(q, limit=15, work=work, kind="leaf")
                ranked = self._ranked(hits, info, "title", best=3)
                rankings += [ranked] * (2 if named else 1)
            if named:
                for scope in primary[:2]:
                    self._note(info, scope, {"ref": "", "he_ref": "", "snippet": ""}, "title")
                    rankings.append([scope])
        for q in queries:
            leaf = searcher.search(q, limit=LEAF_HITS, kind="leaf")
            ranked = self._ranked(leaf, info, "leaf", best=3)
            rankings += [ranked, ranked]
            rankings.append(self._ranked(searcher.search(q, limit=NODE_HITS, kind="node"), info, "node"))
            rankings.append(self._ranked(searcher.search(q, limit=CARD_HITS, kind="card"), info, "card"))
            for name in list(authors)[:3]:
                hits = searcher.search(q, limit=40, author=name, kind="leaf")
                ranked = self._ranked(hits, info, "author", best=3)
                rankings += [ranked, ranked]
                for i, h in enumerate(hits[:10]):
                    seeds.setdefault(h["ref"], (i, h))
            for i, h in enumerate(leaf[:15]):
                if h["ref"] not in seeds or i < seeds[h["ref"]][0]:
                    seeds[h["ref"]] = (i, h)
        ordered = [h for _, h in sorted(seeds.values(), key=lambda t: (t[0], -t[1]["score"]))]
        ordered = [{"ref": m["start"], "title": self.lib.cards.works.get(m["work"], {}).get("en_title", "")}
                   for m in refs_[:3]] + ordered
        base, comm = self._linked(ordered, info)
        rankings += [base] * max(2, len(queries)) + [comm] * 2

        out, per_work = [], {}
        for scope in list(pinned) + [s for s, _ in rrf(rankings)]:
            if len(out) >= limit:
                break
            if any(c["scope"] == scope for c in out):
                continue
            work = self.lib.cards.scopes[scope]["work_slug"]
            if per_work.get(work, 0) >= PER_WORK:
                continue
            per_work[work] = per_work.get(work, 0) + 1
            out.append(self._card(scope, info.get(scope, {"why": {}, "hits": []})))
        result = {"queries": queries, "scopes": out,
                  "next": "Open at most 8 of these with get_structure(scope, query=...), or read a ref with get_content."}
        if refs_:
            result["refs"] = [{"ref": m["ref"], "he_ref": m["he_ref"], "scope": m["scope"]} for m in refs_[:6]]
        if not out:
            result["note"] = "Nothing matched. Write the query in Hebrew and in English, with other wordings."
        return result

    def _first_words(self, scope: str, ref: str) -> str:
        rows = self.lib.rows(scope)
        i = rows.by_ref.get(ref, 0)
        while not rows.rows[i]["leaf"] and rows.children[i]:
            i = rows.children[i][0]
        row = rows.rows[i]
        return snippet_label(self.lib.lines(scope, row["line_start"] + 1, row["line_end"]), 90)[0]

    def _card(self, scope: str, entry: dict) -> dict:
        card = self.lib.cards.scopes[scope]
        out = {"scope": scope, "title": card.get("en_title", ""), "he_title": card.get("he_title", ""),
               "path": "/".join(card.get("category_path") or [])}
        work = self.lib.cards.works.get(card["work_slug"], {})
        if work.get("en_title") and work["en_title"] != out["title"]:
            out["work"] = work["en_title"]
        # the strongest evidence: a ref in the question, then a passage, a node, a card, a link
        hits = sorted(entry["hits"], key=lambda t: t[0])
        hit = next((h for _, h in hits if h.get("ref") and not h["ref"].startswith(("work:", "scope:"))), None)
        sentence = hit["snippet"] if hit else ""
        if hit:
            out["ref"], out["he_ref"] = hit["ref"], hit.get("he_ref", "")
        if not sentence:
            try:
                sentence = self._first_words(scope, hit["ref"] if hit else "")
            except (NotFound, OSError, IndexError):
                sentence = next((h["snippet"] for _, h in hits if h.get("snippet")), "")
        out["sentence"] = sentence[:SENTENCE]
        out["why"] = list(entry["why"])
        return out
