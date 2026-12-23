"""reading_plan: ranges that cover one whole work, checked through get_content itself."""
import json

import pytest

from index import keyword as kw
from index import links
from search import plan, registry
from tests.test_search import card, write_scope

WORDS = "חכמה בינה דעת חסד גבורה תפארת נצח הוד יסוד מלכות "


def body(mark: str, times: int = 4) -> str:
    return f"{mark} {WORDS * times}\n\nPassage {mark} in English."


def chapter(book: str, n: int, segments: int = 3, times: int = 4):
    ref = f"{book} {n}"
    return (ref, f"פרק {n}", [(f"{ref}:{i}", f"פרק {n}:{i}", body(f"{book[:3]}-{n}-{i}", times))
                              for i in range(1, segments + 1)])


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    root = tmp_path_factory.mktemp("plan")
    data, build, snap = root / "data", root / "build", root / "snapshot"
    scopes = data / "scopes"
    for d in (scopes, build, snap / "schemas", snap / "links"):
        d.mkdir(parents=True)
    long_chapter = chapter("Long Book", 5, segments=20)
    books = {
        "long-book": ("Long Book", "ספר ארוך", {"long-book": [chapter("Long Book", n) for n in range(1, 5)]
                                                + [long_chapter]
                                                + [chapter("Long Book", n) for n in range(6, 11)]}),
        "small-book": ("Small Book", "ספר קטן", {"small-book": [chapter("Small Book", 1, 2, 1)]}),
        "gated": ("Gated", "שערים", {"gated": [
            ("Gated, Introduction", "הקדמה", [("Gated, Introduction 1", "הקדמה א", body("intro"))]),
            ("Gated, Gate I", "שער א", [chapter("Gated, Gate I", n) for n in (1, 2)]),
            ("Gated, Epilogue", "חתימה", body("end"))]}),
        "split": ("Split", "מפוצל", {
            "split--one": ("Split, One", [chapter("Split, One", n) for n in (1, 2)]),
            "split--two": ("Split, Two", [chapter("Split, Two", n) for n in (1, 2)])}),
    }
    long_name = "Deep, " + "A Case Study of a Very Long Section Title; " * 8 + "End"          # over 300 characters
    books["deep"] = ("Deep", "עמוק", {"deep": [(long_name, "עמוק א", [(f"{long_name} {i}", f"עמוק {i}", body(f"deep-{i}"))
                                                                   for i in (1, 2)])]})
    cards = []
    for slug, (title, he, parts) in books.items():
        total, rows = 0, []
        for s, tree in parts.items():
            root_title, tree = tree if isinstance(tree, tuple) else (title, tree)
            write_scope(scopes, s, root_title, tree)
            size = plan.tokens((scopes / f"{s}.md").read_text(encoding="utf-8"))
            total += size
            rows.append(card("sub-scope", s, root_title, he, ["Test"], work=f"work:{slug}", layout="default",
                             tokens=size))
        cards += [card("work", slug, title, he, ["Test"], tokens=total), *rows]
        record = [{"slug": s, "file": f"{s}.md", "sidecar": f"{s}.sidecar.jsonl", "layout": "default"} for s in parts]
        (scopes / f"{slug}.scopes.json").write_text(
            json.dumps({"work": title, "slug": slug, "scopes": record}), encoding="utf-8")
        (snap / "schemas" / f"{slug}.json").write_text(json.dumps({"title": title, "heTitle": he, "schema": {
            "nodeType": "JaggedArrayNode", "addressTypes": ["Perek", "Pasuk"],
            "titles": [{"lang": "en", "text": title, "primary": True},
                       {"lang": "he", "text": he, "primary": True}]}}, ensure_ascii=False), encoding="utf-8")
    (data / "cards.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cards),
                                      encoding="utf-8")
    (snap / "links" / "links0.csv").write_text(
        "Citation 1,Citation 2,Conection Type,Text 1,Text 2,Category 1,Category 2\n", encoding="utf-8")
    links.build(snap, set(), build / "links.sqlite", report=lambda m: None)
    kw.build(data, build, workers=0, report=lambda m: None)
    return registry.Service(data, build, snapshot=snap)


@pytest.fixture
def cap(monkeypatch):
    """A small cap, so that small fixtures need several readers."""
    def set_to(tokens):
        monkeypatch.setattr(plan, "CAP", tokens)
    return set_to


def entries(reader):
    return reader["refs"] if "refs" in reader else [reader]


def text_lines(text: str) -> list:
    return [x.strip() for x in text.split("\n") if x.strip() and not x.startswith("#")]


def read_all(service, out) -> list:
    """The lines every reader gets, in order; each ref answers exactly the parts the plan says."""
    lines = []
    for reader in out["readers"]:
        for e in entries(reader):
            first = service.call("get_content", {"ref": e["ref"]})
            assert first.get("parts", 1) == e["parts"], e
            for n in range(1, e["parts"] + 1):
                got = first if n == 1 else service.call("get_content", {"ref": e["ref"], "part": n})
                lines += text_lines(got["text"])
    return lines


def work_lines(service, slug) -> list:
    out = []
    for s in service.lib.cards.primary(slug):
        out += text_lines((service.lib.data / "scopes" / f"{s}.md").read_text(encoding="utf-8"))
    return out


@pytest.mark.parametrize("slug", ["long-book", "small-book", "gated", "split", "deep"])
@pytest.mark.parametrize("limit", [700, 1500, 100_000])
def test_the_ranges_hold_every_passage_once_in_order(service, cap, slug, limit):
    cap(limit)
    out = service.call("reading_plan", {"work": slug})
    if not out["whole"]:
        assert out["tokens"] > limit * plan.MAX_READERS
        return
    assert read_all(service, out) == work_lines(service, slug)
    assert len(out["readers"]) <= plan.MAX_READERS
    assert max(r["tokens"] for r in out["readers"]) <= limit
    assert "not_covered" not in out


def test_a_small_work_gets_one_reader_named_by_title(service):
    out = service.call("reading_plan", {"work": "ספר קטן"})
    assert out["whole"] and out["work"] == "small-book" and out["title"] == "Small Book" and out["he_title"] == "ספר קטן"
    assert [r["ref"] for r in out["readers"]] == ["Small Book"]
    assert out["readers"][0]["parts"] == 1 and out["tokens"] > 0


def test_cuts_fall_between_chapters_and_inside_only_a_chapter_over_the_cap(service, cap):
    cap(1300)
    out = service.call("reading_plan", {"work": "Long Book"})
    refs = [e["ref"] for r in out["readers"] for e in entries(r)]
    assert refs[0] == "Long Book 1-4" or refs[0].startswith("Long Book 1-"), refs
    for ref in refs:
        if ":" in ref:          # a cut inside a chapter: only chapter 5 is over the cap
            assert ref.startswith("Long Book 5:"), refs


def test_a_work_over_the_limit_is_not_planned(service, cap):
    cap(100)
    out = service.call("reading_plan", {"work": "long-book"})
    assert out["whole"] is False and out["tokens"] > 800 and "readers" not in out and out["note"]


def test_an_unknown_work_is_not_found(service):
    out = service.call("reading_plan", {"work": "No Such Book"})
    assert out["not_found"] and "No Such Book" in out["error"]


def test_the_limit_counts_what_the_readers_would_get_headings_too(service, cap, monkeypatch):
    cap(101)
    monkeypatch.setitem(service.lib.cards.works["long-book"], "tokens", 10)          # the card counts no heading
    out = service.call("reading_plan", {"work": "long-book"})
    assert out["whole"] is False and out["tokens"] > 101 * plan.MAX_READERS


def test_a_ref_longer_than_a_typed_query_is_still_read(service):
    ref = service.lib.rows("deep").rows[-1]["ref"]
    assert len(ref) > 300 and "deep-2" in service.call("get_content", {"ref": ref})["text"]


def test_one_passage_over_the_cap_does_not_stretch_the_other_readers(cap):
    cap(100)
    units = [plan.Node("s", f"Book {i}", i, i, size) for i, size in enumerate([150, 60, 60, 60, 60, 60], 1)]
    groups = plan._groups(units)
    assert [sum(u.size for u in g) for g in groups] == [150, 60, 60, 60, 60, 60]


def test_a_work_that_does_not_divide_into_readers_is_not_planned(service, cap):
    cap(20)          # the whole work fits eight readers, one of its passages does not fit one
    out = service.call("reading_plan", {"work": "small-book"})
    assert out["tokens"] <= 20 * plan.MAX_READERS and out["whole"] is False and "readers" not in out


def test_a_reader_never_gets_more_refs_than_the_limit(service, cap, monkeypatch):
    size = service.call("reading_plan", {"work": "gated"})["tokens"]
    for limit in range(size - 1, size // 2, -1):               # a cap under which one reader gets several refs
        cap(limit)
        if max(len(r.get("refs", [])) for r in service.call("reading_plan", {"work": "gated"})["readers"]) > 1:
            break
    monkeypatch.setattr(plan, "MAX_REFS", 1)
    service.planner.cache.clear()
    out = service.call("reading_plan", {"work": "gated"})
    assert out["whole"] and all("refs" not in r for r in out["readers"])
    assert read_all(service, out) == work_lines(service, "gated")
    monkeypatch.setattr(plan, "MAX_READERS", len(out["readers"]) - 1)
    service.planner.cache.clear()
    out = service.call("reading_plan", {"work": "gated"})
    assert out["whole"] is False and "pieces" in out["note"] and "readers" not in out
    service.planner.cache.clear()


def test_ranges_that_never_resolve_cost_a_few_tries_each(service, monkeypatch):
    tried = []
    monkeypatch.setattr(plan, "_parts", lambda lib, refs, ref, first, last: tried.append(ref) or (1 if first is last else None))
    nodes = [plan.Node("s", f"Book {i}", i, i) for i in range(1, 401)]
    out, missing = plan._write(None, None, nodes)
    assert [r["ref"] for r in out] == [n.ref for n in nodes] and not missing
    assert len(tried) < 400 * 20


def test_the_cache_keeps_what_was_used_last(service, monkeypatch):
    monkeypatch.setattr(plan, "_CACHE", 2)
    service.planner.cache.clear()
    for work in ("small-book", "gated", "small-book", "split"):
        service.call("reading_plan", {"work": work})
    assert list(service.planner.cache) == ["small-book", "split"]


def test_a_long_piece_before_many_small_ones_is_split_by_refs(service, cap, monkeypatch):
    """The groups cannot get smaller than the long piece, so only the list of refs can be cut."""
    cap(100)
    nodes = [plan.Node("s", "Letters, Introduction", 1, 1, 90)] + [
        plan.Node("s", f"Letters, To {name}", n, n, 1) for n, name in enumerate(("Ada", "Ben", "Cid", "Dov", "Eli"), 2)]
    monkeypatch.setattr(plan, "_trees", lambda lib, scope: nodes)
    monkeypatch.setattr(plan, "_parts", lambda lib, refs, ref, first, last: 1 if first is last else None)
    monkeypatch.setattr(plan, "MAX_REFS", 2)
    service.planner.cache.clear()
    out = service.call("reading_plan", {"work": "small-book"})
    assert out["whole"] and [len(r.get("refs") or [r]) for r in out["readers"]] == [2, 2, 2]
    assert sum(r["tokens"] for r in out["readers"]) == 95
    monkeypatch.setattr(plan, "MAX_READERS", 2)
    service.planner.cache.clear()
    assert service.call("reading_plan", {"work": "small-book"})["whole"] is False
    service.planner.cache.clear()
