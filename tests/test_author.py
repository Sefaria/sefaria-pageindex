"""other_works: hits from the author's other works only, spread over them."""
import json

import pytest

from index import keyword as kw
from index import links
from search import author, registry
from tests.test_search import card, write_scope

BOOKS = {  # slug: (title, author, passages)
    "asked": ("Asked Book", "Ramchal", ["הגלגול הוא סוד גדול"] * 5),
    "long": ("Long Book", "Ramchal", [f"ענין הגלגול והנשמה חלק {i}" for i in range(8)]),
    "short": ("Short Book", "Ramchal", ["הגלגול בא לתקן את הנשמה", "דבר אחר לגמרי"]),
    "foreign": ("Foreign Book", "Someone Else", ["הגלגול והנשמה אצל אחר"]),
    "nameless": ("Nameless Book", "", ["הגלגול בלי שם מחבר"]),
    "joint": ("Joint Book", "Someone New; Ramchal", ["הגלגול בספר משותף"]),
    "code-a": ("Big Code, Part A", "Codifier", ["דין הגלגול בשבת"] * 4),
    "code-b": ("Big Code, Part B", "Codifier", ["דין הגלגול במועד"] * 4),
    "code-c": ("Big Code, Part C", "Codifier", ["דין הגלגול ביובל"] * 4),
    "letters": ("Letters", "Codifier", ["אגרת על הגלגול"]),
    "vast": ("Vast Book", "Triple", ["הגלגול והנשמה"] * 9),
    "wide": ("Wide Book", "Triple", ["הגלגול והנשמה"] * 9),
    "slim": ("Slim Book", "Triple", ["דברים רבים ושונים על ענין הגלגול בספר הזה", "ועוד דברים אחרים על הגלגול"]),
    "triple": ("Triple Book", "Triple", ["ספר השאלה"]),
    "lonely": ("Lonely Book", "Only One", ["הגלגול בספר יחיד"]),
}


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    root = tmp_path_factory.mktemp("author")
    data, build, snap = root / "data", root / "build", root / "snapshot"
    for d in (data / "scopes", build, snap / "schemas", snap / "links"):
        d.mkdir(parents=True)
    cards = []
    for slug, (title, name, texts) in BOOKS.items():
        write_scope(data / "scopes", slug, title,
                    [(f"{title} 1", "פרק א", [(f"{title} 1:{i}", f"א:{i}", t) for i, t in enumerate(texts, 1)])])
        cards += [card("work", slug, title, title, ["Test"], author=name),
                  card("sub-scope", slug, title, title, ["Test"], work=f"work:{slug}", layout="default", author=name)]
        (data / "scopes" / f"{slug}.scopes.json").write_text(json.dumps({"work": title, "slug": slug, "scopes": [
            {"slug": slug, "file": f"{slug}.md", "sidecar": f"{slug}.sidecar.jsonl", "layout": "default"}]}))
        (snap / "schemas" / f"{slug}.json").write_text(json.dumps({"title": title, "heTitle": title, "schema": {
            "nodeType": "JaggedArrayNode", "addressTypes": ["Perek", "Pasuk"],
            "titles": [{"lang": "en", "text": title, "primary": True}]}}))
    (data / "cards.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cards))
    (snap / "links" / "links0.csv").write_text(
        "Citation 1,Citation 2,Conection Type,Text 1,Text 2,Category 1,Category 2\n")
    links.build(snap, set(), build / "links.sqlite", report=lambda m: None)
    kw.build(data, build, workers=0, report=lambda m: None)
    return registry.Service(data, build, snapshot=snap)


def test_hits_come_from_the_other_works_of_the_author_and_are_spread(service):
    out = service.call("other_works", {"work": "Asked Book", "queries": ["גלגול", "גלגול הנשמה"]})
    assert out["author"] == "Ramchal" and out["other_works"] == 3
    titles = [h["title"] for h in out["hits"]]
    assert titles.count("Long Book") == 8 and titles.count("Short Book") == 1
    assert set(titles[:5]) == {"Long Book", "Short Book", "Joint Book"}
    assert set(titles) == {"Long Book", "Short Book", "Joint Book"}
    assert len({h["ref"] for h in out["hits"]}) == len(out["hits"])
    for hit in out["hits"]:
        assert "גלגול" in service.call("get_content", {"ref": hit["ref"]})["text"]


@pytest.mark.parametrize("work", ["Nameless Book", "Lonely Book"])
def test_no_author_or_no_other_work_says_so(service, work):
    out = service.call("other_works", {"work": work, "queries": ["גלגול"]})
    assert out["hits"] == [] and out["other_works"] == 0 and out["note"]


def test_no_match_no_words_and_no_such_work(service):
    assert "note" in service.call("other_works", {"work": "asked", "queries": ["תפוחים"]})
    assert service.call("other_works", {"work": "asked", "queries": [" "]})["not_found"]
    assert service.call("other_works", {"work": "Missing", "queries": ["גלגול"]})["not_found"]


def test_a_joint_author_reaches_the_works_of_each(service):
    out = service.call("other_works", {"work": "Joint Book", "queries": ["גלגול"]})
    assert {h["title"] for h in out["hits"]} == {"Asked Book", "Long Book", "Short Book"}


def test_the_sections_of_one_book_share_its_places(service):
    out = service.call("other_works", {"work": "Big Code, Part A", "queries": ["גלגול"]})
    titles = [h["title"] for h in out["hits"]]
    assert sum(t.startswith("Big Code") for t in titles[:4]) == author.PER_BOOK and "Letters" in titles[:4]


def test_queries_are_trimmed_counted_once_and_bounded(service, monkeypatch):
    asked = []
    real = type(service.lib.searcher).page
    monkeypatch.setattr(type(service.lib.searcher), "page", lambda self, q, *a, **k: asked.append(q) or real(self, q, *a, **k))
    service.call("other_works", {"work": "asked", "queries": ["גלגול", " גלגול ", "?!"] + [f"מילה{i}" for i in range(50)]})
    assert asked[0] == "גלגול" and len(asked) == len(set(asked)) == author.MAX_QUERIES
    assert service.call("other_works", {"work": "nameless", "queries": ["?!"]})["not_found"]


def test_a_very_long_book_does_not_hide_a_short_one(service, monkeypatch):
    monkeypatch.setattr(author, "POOL", 5)          # Long Book alone fills it
    titles = {h["title"] for h in service.call("other_works", {"work": "asked", "queries": ["ענין הגלגול והנשמה חלק"]})["hits"]}
    assert {"Long Book", "Short Book"} <= titles


def test_places_left_over_go_to_the_next_best_hits(service):
    hits = service.call("other_works", {"work": "Letters", "queries": ["גלגול"]})["hits"]
    assert len(hits) == author.MAX_HITS and all(h["title"].startswith("Big Code") for h in hits)


def test_two_very_long_books_do_not_hide_a_third(service, monkeypatch):
    monkeypatch.setattr(author, "POOL", 6)
    hits = service.call("other_works", {"work": "triple", "queries": ["הגלגול והנשמה"]})["hits"]
    titles = [h["title"] for h in hits]
    assert titles.count("Slim Book") == 2 and len({h["ref"] for h in hits}) == len(hits)
    assert {titles[:8].count(t) for t in ("Vast Book", "Wide Book")} == {author.PER_BOOK}


def test_one_search_is_enough_when_no_pool_is_full(service, monkeypatch):
    asked = []
    real = type(service.lib.searcher).page
    monkeypatch.setattr(type(service.lib.searcher), "page", lambda self, q, *a, **k: asked.append(q) or real(self, q, *a, **k))
    service.call("other_works", {"work": "asked", "queries": ["גלגול", "נשמה"]})
    assert asked == ["גלגול", "נשמה"]
