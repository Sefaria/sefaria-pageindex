import gzip
import json

import pytest

from index import keyword as kw
from spi.cli import main


def write_scope(root, slug, layout, tree):
    """`tree`: (ref, he_ref, body or None, children, extra tree fields)."""
    lines, rows, nodes = [], [], []

    def add(node, level):
        ref, he_ref, body, children, extra = node
        start = len(lines) + 1
        lines.extend([f"{'#' * level} {ref}", ""])
        if body is not None:
            for part in body:
                lines.extend([part, ""])
        row = {"ref": ref, "he_ref": he_ref, "level": level, "line_start": start, "leaf": body is not None}
        rows.append(row)
        out = {"title": ref, "ref": ref, "line_num": start, **extra}
        out["nodes"] = [add(c, level + 1) for c in children]
        row["line_end"] = len(lines)
        return out

    nodes.append(add(tree, 1))
    (root / f"{slug}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / f"{slug}.sidecar.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (root / f"{slug}.tree.json").write_text(json.dumps({"structure": nodes}, ensure_ascii=False), encoding="utf-8")
    return {"slug": slug, "layout": layout, "file": f"{slug}.md", "sidecar": f"{slug}.sidecar.jsonl"}


def leaf(ref, he, en, **extra):
    return (ref, "", [he, en], [], extra)


def write_work(root, name, slug, scopes):
    (root / f"{slug}.scopes.json").write_text(json.dumps({"work": name, "slug": slug, "scopes": scopes}),
                                              encoding="utf-8")


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    base = tmp_path_factory.mktemp("kw")
    data, build = base / "data", base / "build"
    root = data / "scopes"
    root.mkdir(parents=True)
    v1 = leaf("Genesis 1:1", "בְּרֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים", "When God began to create heaven and earth")
    v2 = leaf("Genesis 1:2", "וְהָאָרֶץ הָיְתָה תֹהוּ", "the earth being unformed and void")
    chapter = ("Genesis 1", "בראשית א׳", None, [v1, v2], {"note": "creation of the world"})
    write_work(root, "Genesis", "genesis",
               [write_scope(root, "genesis", "default", ("Genesis", "בראשית", None, [chapter], {}))])
    quote = leaf("Comm 1:1", "כמו שכתוב בראשית ברא אלהים ועוד דברים רבים", "As it is written")
    perek = ("Comm Chapter 1", "פרק א׳", None, [quote], {"summary": "A chapter about cosmology"})
    write_work(root, "Comm", "comm", [
        write_scope(root, "comm", "default", ("Comm", "פירוש", None, [quote], {})),
        write_scope(root, "comm-by-perek", "by-perek", ("Comm", "פירוש", None, [perek], {}))])
    write_work(root, "Split", "split", [
        write_scope(root, "split--1", "by-perek",
                    ("Split part 1", "", None, [leaf("Split 1:1", "תפילין של ראש", "phylacteries")], {}))])
    cards = [{"id": "scope:genesis", "level": "sub-scope", "slug": "genesis", "en_title": "Genesis",
              "he_title": "בראשית", "category_path": ["Tanakh", "Torah"], "description": "First book"},
             {"id": "work:genesis", "level": "work", "slug": "genesis", "en_title": "Genesis", "he_title": "בראשית",
              "category_path": ["Tanakh", "Torah"], "corpus": "Torah", "languages": ["he", "en"]},
             {"id": "cat:Tanakh", "level": "category", "en_title": "Tanakh", "category_path": ["Tanakh"]}]
    (data / "cards.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cards), encoding="utf-8")
    seed = data / "seed" / "toc_index"
    seed.mkdir(parents=True)
    with gzip.open(seed / "torah.json.gz", "wt", encoding="utf-8") as f:
        json.dump({"books": [{"entries": [[1, 1, 1, "Genesis 1", "", "מעשה מרכבה"]]}]}, f, ensure_ascii=False)
    kw.build(data, build, workers=0, report=lambda m: None)
    return data, build


def search(library, query, **kwargs):
    return kw.Searcher(library[1]).search(query, **kwargs)


def refs(hits):
    return [h["ref"] for h in hits]


def test_hit_fields_and_base_text_first(library):
    hit = search(library, "בראשית ברא")[0]
    assert hit["ref"] == "Genesis 1:1" and hit["kind"] == "leaf" and hit["scope"] == "genesis"
    assert hit["work"] == "genesis" and hit["category"] == "Tanakh/Torah" and hit["score"] > 0
    assert hit["title"] == "Genesis" and "בְּרֵאשִׁ֖ית" in hit["snippet"]


def test_english_stemming_and_niqqud_query(library):
    assert refs(search(library, "creating the heavens"))[0] == "Genesis 1:1"
    assert refs(search(library, "תֹהוּ"))[0] == "Genesis 1:2"


def test_prefix_and_spelling_variant(library):
    assert "Genesis 1:2" in refs(search(library, "בארץ"))
    assert refs(search(library, "תפלין"))[0] == "Split 1:1"


def test_nodes_cards_and_toc(library):
    hit = search(library, "creation of the world", kind="node")[0]
    assert hit["ref"] == "Genesis 1" and hit["source"] == "note"
    assert refs(search(library, "מעשה מרכבה"))[0] == "Genesis 1"
    assert refs(search(library, "first book", kind="card")) == ["scope:genesis"]
    assert search(library, "Tanakh", kind="card", category="Tanakh")


def test_each_ref_once_and_alternate_layout_nodes(library):
    all_hits = search(library, "cosmology written בראשית ברא", limit=50)
    assert len(refs(all_hits)) == len(set(refs(all_hits)))
    node = [h for h in all_hits if h["ref"] == "Comm Chapter 1"][0]
    assert node["scope"] == "comm-by-perek" and node["source"] == "summary"


def test_filters(library):
    assert refs(search(library, "בראשית", scope="comm", kind="leaf")) == ["Comm 1:1"]
    assert "Comm 1:1" not in refs(search(library, "בראשית", category="Tanakh"))
    assert refs(search(library, "written", work="Comm")) == ["Comm 1:1"]
    assert "Comm 1:1" in refs(search(library, "written", scope="comm-by-perek"))
    assert search(library, "בראשית", scope="nowhere") == []
    assert search(library, "!!!") == []


def test_parity(library, capsys):
    res = kw.parity(*library)
    assert (res["scopes"], res["missing"], res["mismatches"]) == (4, 0, 0)
    assert main(["kw", "parity", "--data", str(library[0]), "--build-dir", str(library[1])]) == 0
    assert "scopes: 4 missing: 0 leaf mismatches: 0" in capsys.readouterr().out


def test_refresh_replaces_one_scope(library):
    data, build = library
    root = data / "scopes"
    v = leaf("Split 1:2", "מזוזה", "doorpost")
    write_scope(root, "split--1", "by-perek", ("Split part 1", "", None, [v], {}))
    bad = kw.parity(data, build)
    assert bad["missing"] == 1 and bad["mismatches"] == 2
    assert kw.refresh("split--1", data, build) == 2
    assert refs(search(library, "מזוזה")) == ["Split 1:2"]
    assert search(library, "phylacteries") == []
    assert kw.parity(data, build)["mismatches"] == 0


def test_rebuild_swaps_the_live_index(library, capsys):
    data, build = library
    before = kw.index_path(build).resolve()
    assert main(["kw", "build", "--data", str(data), "--build-dir", str(build)]) == 0
    after = kw.index_path(build).resolve()
    assert after != before and not before.exists()
    assert main(["kw", "בראשית ברא", "--scope", "genesis", "--json", "--build-dir", str(build)]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])[0]["ref"] == "Genesis 1:1"


def test_interrupted_build_resumes_without_duplicates(library, monkeypatch, tmp_path):
    data, _ = library
    monkeypatch.setattr(kw, "COMMIT_EVERY", 1)
    real, calls = kw.add_doc, []

    def failing(writer, doc):
        calls.append(doc["work"])
        if doc["work"] == "genesis":
            raise RuntimeError("stopped")
        real(writer, doc)

    monkeypatch.setattr(kw, "add_doc", failing)
    with pytest.raises(RuntimeError):
        kw.build(data, tmp_path, workers=0, report=lambda m: None)
    assert not kw.index_path(tmp_path).exists()
    monkeypatch.setattr(kw, "add_doc", real)
    said = []
    kw.build(data, tmp_path, workers=0, report=said.append)
    assert said[0].startswith("resume: 1 works")
    res = kw.parity(data, tmp_path)
    assert (res["missing"], res["mismatches"]) == (0, 0)


ROOT_WORDS = {
    "plene": "דין שמיטה בשנה השביעית", "article": "מצות השמטה נוהגת בארץ", "plural": "ושמטות ויובלות",
    "below": "שנאמר למטה המטה מטה", "quote": "ושנאמר בתורה", "said": "כך נאמר בתורה",
    "tabernacle": "מלאכת המשכן", "neighbour": "שכן טוב", "commandment": "מצוה גדולה", "bread": "אכילת מצה",
    "method": "שיטה אחת", "fool": "חרש שוטה וקטן", "saw": "משור",
    "late": "ירד למטה מן ההר. וקיים דין שמיטה כהלכתו",
    "came": "ויבא אליו", "bed": "מטת עץ",
    "on_bed": "על המטה", "on_neighbour": "על שכן", "pledge": "משכון " * 8,
    "tent": "משכן " + " ".join(["דברים", "אחרים", "רבים", "מאד"] * 10), "when": "כשיבא לביתו",
    **{f"plain{i}": "מישור רחב" for i in range(8)},
    # a noun whose ש is its own letter is met with the article before that ש
    **{f"art{i}": "זמן השמטה" for i in range(5)}, **{f"full{i}": "דיני השמיטה" for i in range(5)},
}


@pytest.fixture(scope="module")
def roots(tmp_path_factory):
    base = tmp_path_factory.mktemp("roots")
    data, build = base / "data", base / "build"
    root = data / "scopes"
    root.mkdir(parents=True)
    leaves = [leaf(name, he, "") for name, he in ROOT_WORDS.items()]
    write_work(root, "Roots", "roots",
               [write_scope(root, "roots", "default", ("Roots", "", None, leaves, {}))])
    kw.build(data, build, workers=0, report=lambda m: None)
    return data, build


def found(roots, query):
    return refs(search(roots, query, limit=30, kind="leaf"))


SHEMITA_LEAVES = sorted(["article", "late", "plene", "plural"] + [f"{a}{i}" for a in ("art", "full") for i in range(5)])


@pytest.mark.parametrize("query", ["שמטה", "שמיטה", "שמיטות"])
def test_a_shin_met_after_the_article_is_the_words_own_letter(roots, query):
    assert sorted(found(roots, query)) == SHEMITA_LEAVES


def test_a_construct_form_takes_no_article_so_its_he_ending_is_tried(roots):
    assert "bed" not in found(roots, "שמטת")


@pytest.mark.parametrize("query,bare", [("שנאמר", "said"), ("כשיבא", "came")])
def test_a_prefix_shin_still_finds_the_bare_word(roots, query, bare):
    assert bare in found(roots, query)


def test_a_root_mem_ranks_the_word_above_its_bare_stem(roots):
    got = found(roots, "משכן")
    assert got.index("tabernacle") < got.index("neighbour")


def test_a_page_with_only_another_spelling_never_passes_one_with_the_word(roots):
    # the word's own forms, then another spelling, then what only the stem matches
    assert found(roots, "משכן") == ["tabernacle", "tent", "pledge", "neighbour", "on_neighbour"]
    as_written = {"plene", "late"} | {f"full{i}" for i in range(5)}
    assert set(found(roots, "שמיטה")[:len(as_written)]) == as_written


@pytest.fixture
def common_al(monkeypatch):
    """על is too common to count alone, as in the full library; only a phrase can then join it to its neighbour."""
    monkeypatch.setattr(kw.Searcher, "_common", lambda self, field, value: value == "על")


def test_a_phrase_is_not_matched_through_a_cut_shin(roots, common_al):
    assert "on_bed" not in found(roots, "על השמטה")


def test_a_phrase_does_not_lift_the_stem_of_a_cut_mem(roots, common_al):
    got = found(roots, "על משכן")
    assert got.index("on_neighbour") > got.index("tabernacle")


def test_the_snippet_is_the_sentence_holding_the_word(roots):
    hits = {h["ref"]: h["snippet"] for h in search(roots, "שמטה", limit=30)}
    assert "שמיטה" in hits["late"] and "למטה" not in hits["late"]


def test_a_word_the_corpus_never_holds_still_matches_by_its_stem(roots):
    assert "tabernacle" in found(roots, "שמשכן")


def test_a_word_the_corpus_does_not_hold_finds_nothing(roots):
    searcher = kw.Searcher(roots[1])
    assert searcher.page("שמזגזג") == ([], 0, False)
    assert searcher.page("זגזגזג") == ([], 0, False)


@pytest.mark.parametrize("size,number", [(0, 1), (10, 0), (-1, 1)])
def test_a_page_and_its_size_start_at_one(roots, size, number):
    with pytest.raises(ValueError):
        kw.Searcher(roots[1]).page("שמטה", size, number)


@pytest.mark.parametrize("query", ["דשמיטה", "שבשמיטה", "שהשמטה", "כשהשמטה"])
def test_prefixes_before_a_root_shin_are_taken_off(roots, query):
    assert sorted(found(roots, query)) == SHEMITA_LEAVES


def test_every_own_form_is_matched_beyond_the_cap(roots, monkeypatch):
    every = found(roots, "שמטה")
    monkeypatch.setattr(kw, "MAX_FORMS", 1)
    capped = found(roots, "שמטה")
    own = {"article", "plural"} | {f"art{i}" for i in range(5)}
    assert own <= set(capped) <= set(every)


def test_the_forms_of_a_word_are_looked_up_once_per_searcher(roots, monkeypatch):
    calls, real = [], kw.nz.query_forms
    monkeypatch.setattr(kw.nz, "query_forms", lambda *a: calls.append(a[0]) or real(*a))
    searcher = kw.Searcher(roots[1])
    first = searcher.search("שמטה")
    assert searcher.search("שמטה") == first and len(calls) == 1
    assert kw.Searcher(roots[1]).search("שמטה") == first and len(calls) == 2
