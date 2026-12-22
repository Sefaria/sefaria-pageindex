"""Step 5: scope tree levels, cards (with and without catalog descriptions), stats, tree skip/resume, dry-run."""
import json
import os
import time

import pytest

from index import scopes as sc
from index import trees


# ---------------------------------------------------------------- fixtures

CATALOG = [
    {"title": "רסיסי לילה", "author": "צדוק",
     "description": "Load when a question needs Resisei Layla (רסיסי לילה) by Tzadok HaKohen: insights on the "
                    "holidays, especially Purim. Page 1 is the how-to-read guide; each later page is one Chapter."},
    {"title": "תוספות על התנ״ך", "description": "Load when a question asks how Da'at Zekenim (תוספות על התנ״ך) explains "
                                                   "Tanakh. Page 1 is the guide."},
    {"title": "מפת הספרייה · Library Map", "description": None},
]


def row(ref, level, start, end, leaf=False, **kw):
    r = {"ref": ref, "he_ref": "", "level": level, "line_start": start, "line_end": end, "he_chars": 1, "en_chars": 1,
         "tok_est": 10, "leaf": leaf, "he_version": "h", "en_version": "e", "source_sha256": "abc123"}
    r.update(kw)
    return r


def write_scope(dirpath, slug, rows, md=None):
    md = md if md is not None else "".join(
        f"{'#' * r['level']} {r['ref']}\n\n" + ("text\n\n" if r["leaf"] else "") for r in rows)
    (dirpath / f"{slug}.md").write_text(md, encoding="utf-8")
    (dirpath / f"{slug}.sidecar.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return dirpath / f"{slug}.md"


def simple_rows():
    return [row("W", 1, 1, 12), row("W 1", 2, 3, 8), row("W 1:1", 3, 5, 8, True), row("W 2", 2, 9, 12, True)]


# ---------------------------------------------------------------- levels

def test_corpus_rule():
    assert sc.corpus_of(["Tanakh", "Torah"]) == "Torah"
    assert sc.corpus_of(["Talmud", "Bavli", "Seder Zeraim"]) == "Bavli Seder Zeraim"
    assert sc.corpus_of(["Talmud", "Bavli", "Rishonim on Talmud", "Tosafot", "Seder Zeraim"]) == "Rishonim on Talmud"
    assert sc.corpus_of(["Halakhah", "Shulchan Arukh", "Commentary", "Kaf HaChayim"]) == "Shulchan Arukh"
    assert sc.corpus_of(["Kabbalah"]) == "Kabbalah"
    assert sc.top_category(["Tanakh", "Torah"]) == "Tanakh"


def test_subtree_nesting_and_groups():
    recs = [
        {"slug": "w--intro", "title": "Intro", "parent": "w", "nodes": 5, "depth": 2, "outline_tokens": 50,
         "file": "w--intro.md", "layout": "default"},
        {"slug": "w--cm--1-to-9", "title": "CM 1-9", "parent": "w--cm", "nodes": 90, "depth": 3, "outline_tokens": 900,
         "file": "x.md", "layout": "default"},
    ]
    top = sc.work_subtree("w", recs, {}, "work:w")
    ids = sorted(n["id"] for n in top)
    assert ids == ["scope-group:w--cm", "scope:w--intro"]          # a missing parent becomes a group node
    group = next(n for n in top if n["id"].startswith("scope-group"))
    assert [c["id"] for c in group["children"]] == ["scope:w--cm--1-to-9"]
    assert group["leaf"] is False and group["children"][0]["leaf"] is True


def test_levels_and_stats():
    leaf = sc._node("scope:a", "sub-scope", "A", leaf=True, nodes_count=10, outline_tokens=100)
    big = sc._node("scope:b", "sub-scope", "B", leaf=True, nodes_count=3999, outline_tokens=39999)
    work = sc._node("work:a", "work", "A")
    work["children"] = [leaf, big]
    corpus = sc._node("corpus:T/Torah", "corpus", "Torah")
    corpus["children"] = [work]
    cat = sc._node("cat:T", "category", "T")
    cat["children"] = [corpus]
    root = sc._node("root", "root", "Sefaria")
    root["children"] = [cat]
    st = sc.compute_stats(root, works=1, cards=7)
    assert st == {"levels": 5, "max_leaf_nodes": 3999, "max_outline_tokens": 39999, "leaf_scopes": 2, "works": 1,
                  "cards": 7}
    assert [sc.LEVELS[i] for i in range(5)] == ["root", "category", "corpus", "work", "sub-scope"]


# ---------------------------------------------------------------- cards

def test_catalog_blurb_and_match():
    idx = sc.catalog_index(CATALOG)
    assert sc.catalog_blurb(CATALOG[0]) == "insights on the holidays, especially Purim."
    assert sc.catalog_blurb(CATALOG[1]) == ""                 # the commentary form has no blurb part
    assert sc.norm_title('רסיסי לילה') in idx and sc.norm_title("תוספות על התנ״ך") in idx


def test_description_sources():
    idx = sc.catalog_index(CATALOG)
    d, src = sc.work_description("רסיסי לילה", "Schema text. More.", "Short.", idx)
    assert (d, src) == ("insights on the holidays, especially Purim.", "catalogue")
    d, src = sc.work_description("אחר", "Schema text. More.", "Short.", idx)
    assert (d, src) == ("Schema text.", "schema")
    d, src = sc.work_description("אחר", "", "Short one.", idx)
    assert (d, src) == ("Short one.", "toc")
    assert sc.work_description("אחר", "", "", idx) == ("", "none")
    # a catalog item without a blurb falls through to the schema description
    assert sc.work_description("תוספות על התנ״ך", "Da'at Zekenim notes.", "", idx) == ("Da'at Zekenim notes.", "schema")


def test_sidecar_summary(tmp_path):
    md = write_scope(tmp_path, "w", simple_rows())
    sm = sc.sidecar_summary(tmp_path / "w.sidecar.jsonl")
    assert sm["segments"] == 2 and sm["tokens"] == 10
    assert (sm["first_ref"], sm["last_ref"]) == ("W 1:1", "W 2")
    assert sm["top_sections"] == ["W 1", "W 2"]
    assert md.exists()


def test_work_card_with_and_without_catalog():
    sm = [{"segments": 2, "tokens": 20, "first_ref": "W 1:1", "last_ref": "W 2", "top_sections": ["W 1", "W 2"]}]
    rec = {"slug": "w", "stub": False, "he_version": "h", "en_version": None, "scopes": [{}]}
    schema = {"heTitle": "רסיסי לילה", "authors": [{"en": "Tzadok", "he": "צדוק"}], "era": "AH",
              "enDesc": "Schema desc.", "compDateString": {"en": " (c.1900 CE)"}}
    work = {"title": "Resisei Layla", "categories": ["Chasidut", "R' Tzadok HaKohen"]}
    idx = sc.catalog_index(CATALOG)
    c = sc.work_card(work, schema, {}, rec, sm, idx)
    assert c["description_source"] == "catalogue" and c["description"].startswith("insights")
    assert c["languages"] == ["he"] and c["author"] == "Tzadok" and c["era"] == "AH" and c["date"] == "c.1900 CE"
    assert c["category_path"] == ["Chasidut", "R' Tzadok HaKohen"] and c["corpus"] == "R' Tzadok HaKohen"
    assert c["ref_range"] == {"first": "W 1:1", "last": "W 2"} and c["segments"] == 2 and c["tokens"] == 20
    c2 = sc.work_card(work, schema, {}, rec, sm, {})
    assert c2["description_source"] == "schema" and c2["description"] == "Schema desc."
    c3 = sc.work_card(work, {"heTitle": "x"}, {}, rec, sm, {})
    assert c3["description"] == "" and c3["description_source"] == "none"


def test_scope_card_inherits_work():
    wc = {"id": "work:w", "category_path": ["A"], "author": "X", "era": "RI", "languages": ["he"],
          "description": "d", "description_source": "toc"}
    sm = {"he_ref": "וו", "first_ref": "a", "last_ref": "b", "segments": 3, "tokens": 9, "top_sections": ["s"]}
    c = sc.scope_card({"slug": "w--1", "title": "W 1", "layout": "default", "nodes": 4, "outline_tokens": 40}, sm, wc)
    assert c["id"] == "scope:w--1" and c["work"] == "work:w" and c["description_source"] == "toc"
    assert c["segments"] == 3 and c["ref_range"] == {"first": "a", "last": "b"}


def test_size_report(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "a.md").write_text("x" * 100)
    (d / "a.tree.json").write_text("y" * 50)
    (d / "skip.tmp").write_text("z" * 999)
    rep = sc.size_report(d, tmp_path / "r" / "size.md")
    assert rep["by"][".md"]["bytes"] == 100 and rep["by"][".tree.json"]["bytes"] == 50 and ".tmp" not in rep["by"]
    text = (tmp_path / "r" / "size.md").read_text()
    import re
    assert re.search(r"^lfs data GB: [0-9.]+$", text, re.M) and re.search(r"^free disk GB: [0-9.]+$", text, re.M)


# ---------------------------------------------------------------- trees: refs, skip and resume

def test_tree_has_refs_and_anchor(tmp_path):
    rows = simple_rows()
    rows[2]["anchor"] = True
    md = write_scope(tmp_path, "w", rows)
    t = trees.build_scope_tree(md)
    flat = [n for n, _ in trees.walk(t["structure"])]
    assert [n["ref"] for n in flat] == [r["ref"] for r in rows]
    assert [n["node_id"] for n in flat] == ["0000", "0001", "0002", "0003"]       # positional, ref is identity
    assert [bool(n.get("anchor")) for n in flat] == [False, False, True, False]
    assert t["source_sha256"] == "abc123" and t["nodes"] == 4


def test_stub_scope_is_one_node(tmp_path):
    md = write_scope(tmp_path, "stub", [row("Stub", 1, 1, 1)], md="# Stub\n")
    t = trees.build_scope_tree(md)
    assert t["nodes"] == 1 and len(t["structure"]) == 1 and t["structure"][0]["ref"] == "Stub"


def test_attach_refs_refuses_a_mismatch(tmp_path):
    md = write_scope(tmp_path, "w", simple_rows())
    base = trees.build_tree(md)
    bad = simple_rows()
    bad[1]["ref"] = "W 9"
    with pytest.raises(ValueError):
        trees.attach_refs(base["structure"], bad)
    with pytest.raises(ValueError):
        trees.attach_refs(trees.build_tree(md)["structure"], simple_rows()[:3])


def test_skip_and_resume_logic(tmp_path):
    md = write_scope(tmp_path, "w", simple_rows())
    assert not trees.tree_is_current(md)                        # no tree yet
    out = trees.write_scope_tree(md)
    assert out.name == "w.tree.json" and trees.tree_is_current(md)
    # older than the markdown: rebuild
    old = time.time() - 100
    os.utime(out, (old, old))
    assert not trees.tree_is_current(md)
    trees.write_scope_tree(md)
    assert trees.tree_is_current(md)
    # same mtime order but the source hash moved: rebuild
    rows = simple_rows()
    for r in rows:
        r["source_sha256"] = "other"
    write_scope(tmp_path, "w", rows, md=md.read_text())
    future = time.time() + 100
    os.utime(out, (future, future))
    assert not trees.tree_is_current(md)
    # a tree without the new header (a Step 4 tree) is not current either
    out.write_text(json.dumps({"doc_name": "w", "structure": []}))
    os.utime(out, (future, future))
    assert not trees.tree_is_current(md)


def test_build_trees_resumes(tmp_path):
    from spi.commands import index as cmd
    paths = [write_scope(tmp_path, f"s{i}", simple_rows()) for i in range(3)]
    r1 = cmd.build_trees(paths, workers=1, max_seconds=None)
    assert (r1["built"], r1["skipped"], r1["errors"]) == (3, 0, 0)
    (tmp_path / "s1.tree.json").unlink()
    r2 = cmd.build_trees(paths, workers=1)
    assert (r2["built"], r2["skipped"]) == (1, 2)
    assert cmd.build_trees(paths, workers=9)["built"] == 0        # workers are capped, nothing to do


def test_dry_run_output_format(tmp_path, capsys, monkeypatch):
    from corpus import gen
    from spi.commands import index as cmd
    work = {"title": "Toy Work"}
    slug = gen.work_slug("Toy Work")
    recs = [{"slug": f"{slug}-{i}", "file": f"{slug}-{i}.md", "sidecar": f"{slug}-{i}.sidecar.jsonl"}
            for i in range(2)]
    (tmp_path / f"{slug}.scopes.json").write_text(json.dumps({"work": "Toy Work", "slug": slug, "scopes": recs}))
    for r in recs:
        write_scope(tmp_path, r["slug"], simple_rows())
    monkeypatch.setattr("corpus.snapshot.works_for_list", lambda name: [work])

    class A:
        list, dry_run, force, out, workers, max_seconds = "core", True, False, str(tmp_path), 3, None

    assert cmd._build_trees(A) == 0
    assert capsys.readouterr().out == "scopes: 2 to build: 2\n"
    trees.write_scope_tree(tmp_path / f"{slug}-0.md")
    cmd._build_trees(A)
    assert capsys.readouterr().out == "scopes: 2 to build: 1\n"
