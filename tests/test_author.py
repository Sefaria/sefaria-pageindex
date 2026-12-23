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
    assert out["author"] == "Ramchal" and out["other_works"] == 2
    titles = [h["title"] for h in out["hits"]]
    assert titles.count("Long Book") == author.PER_WORK and titles.count("Short Book") == 1
    assert set(titles) == {"Long Book", "Short Book"}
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
