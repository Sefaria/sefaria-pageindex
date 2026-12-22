"""The amud level of a by-perek tree that is a work's primary layout: generator, caps, search, swap, level audit."""
import json
from pathlib import Path

import pytest

from corpus import gen, split as sp, validate as val
from index import keyword as kw
from index import links
from index import trees
from jobs import shards as js
from scripts import coverage as cov
from scripts import swap as sw
from search import registry
from tests.test_gen import jagged, mk_inputs


def tractate():
    """2b is shared by the two perakim: lines 1-2 end the first, line 3 opens the second."""
    he = [[], [], ["אלף " * 200, "בית " * 200], ["גימל " * 200, "דלת " * 200, "הא " * 200], ["ואו", "זין"]]
    alt = {"Chapters": {"nodes": [
        {"nodeType": "ArrayMapNode", "wholeRef": "Ber 2a:1-2b:2", "titles": [
            {"lang": "en", "text": "Chapter 1; One", "primary": True}]},
        {"nodeType": "ArrayMapNode", "wholeRef": "Ber 2b:3-3a:2", "titles": [
            {"lang": "en", "text": "Chapter 2; Two", "primary": True}]},
    ]}}
    return mk_inputs("Ber", jagged(2, ["Talmud", "Integer"]), he, [], alts=alt)


def plan(monkeypatch, cap):
    """The plan of the tractate when the amud tree does not fit and the perek tree (two nodes fewer) is used."""
    monkeypatch.setattr(sp, "MAX_NODES", cap)
    inp = tractate()
    return inp, gen.plan_work(inp.work, inp=inp)


def shape(node):
    return [(n.ref, lv) for n, lv in sp.walk(node)]


def leaves(node):
    return [(n.ref, n.he_ref, n.he, n.en) for n, _ in sp.walk(node) if n.leaf]


def build(monkeypatch, tmp_path, cap=9):
    inp, res = plan(monkeypatch, cap)
    data = gen.write_work(res, tmp_path)
    for s in data["scopes"]:
        trees.write_scope_tree(tmp_path / s["file"])
    return inp, res, data


def test_primary_by_perek_gets_an_amud_level_with_exact_ranges(monkeypatch, tmp_path):
    inp, res, data = build(monkeypatch, tmp_path)          # 10 nodes without amuds is over 9: two scopes
    root, _ = gen.build_tree(inp)
    assert [s.slug for s in res["scopes"]] == ["ber--chapter-1-one", "ber--chapter-2-two"]
    one, two = (shape(s.node) for s in res["scopes"])
    assert one == [("Chapter 1; One (Ber 2a:1-2b:2)", 1), ("Ber 2a", 2), ("Ber 2a:1", 3), ("Ber 2a:2", 3),
                   ("Ber 2b:1-2", 2), ("Ber 2b:1", 3), ("Ber 2b:2", 3)]
    assert two == [("Chapter 2; Two (Ber 2b:3-3a:2)", 1), ("Ber 2b:3-3", 2), ("Ber 2b:3", 3), ("Ber 3a", 2),
                   ("Ber 3a:1", 3), ("Ber 3a:2", 3)]
    assert [x for s in res["scopes"] for x in leaves(s.node)] == leaves(root)
    rows = gen.val.load_sidecar(tmp_path / data["scopes"][0]["file"])
    amud = [r for r in rows if r.get("amud")]
    assert [(r["ref"], r["he_ref"]) for r in amud] == [("Ber 2a", "כותרת ב׳ א"), ("Ber 2b:1-2", "כותרת ב׳ ב:א׳-ב׳")]
    for s in data["scopes"]:
        assert val.validate_file(tmp_path / s["file"]) == []


def test_caps_do_not_count_the_amud_level(monkeypatch, tmp_path):
    inp, res, data = build(monkeypatch, tmp_path, cap=10)    # one scope of 10 nodes, 14 with its amud nodes
    assert [s.slug for s in res["scopes"]] == ["ber"] and not res["scopes"][0].over
    assert data["scopes"][0]["nodes"] == 14
    assert val.validate_file(tmp_path / "ber.md") == []
    rows = val.load_sidecar(tmp_path / "ber.md")
    assert len(val.without_amuds(rows)) == 10 and max(r["level"] for r in val.without_amuds(rows)) == 3
    monkeypatch.setattr(sp, "MAX_NODES", 9)
    assert [v.rule for v in val.validate_file(tmp_path / "ber.md")] == ["node-cap"]


def test_the_extra_by_perek_tree_of_a_work_with_a_default_tree_is_unchanged():
    inp = tractate()
    res = gen.plan_work(inp.work, inp=inp)
    assert [s.layout for s in res["scopes"]] == ["default", "by-perek"]
    assert all(n.kind != "amud" for s in res["scopes"] for n, _ in sp.walk(s.node))


def test_a_line_range_of_one_amud_is_not_grouped_again():
    he = [[], [], ["a", "b", "c"]]
    root, _ = gen.build_tree(mk_inputs("T", jagged(2, ["Talmud", "Integer"]), he, []))
    run = sp.Node(ref="T 2a:1-2", kind="range", kids=root.kids[0].kids[:2])
    gen.add_amud_level(run, {a.rel: a for a in root.kids})
    assert [k.ref for k in run.kids] == ["T 2a:1", "T 2a:2"]


@pytest.fixture
def service(monkeypatch, tmp_path):
    data, index, snap = tmp_path / "data", tmp_path / "build", tmp_path / "snapshot"
    scopes = data / "scopes"
    for d in (scopes, index, snap / "schemas", snap / "links"):
        d.mkdir(parents=True)
    inp, res, rec = build(monkeypatch, scopes)
    cards = [{"id": "work:ber", "level": "work", "slug": "ber", "en_title": "Ber", "he_title": "כותרת",
              "category_path": ["Talmud"], "author": "", "description": ""}]
    cards += [{"id": f"scope:{s['slug']}", "level": "sub-scope", "slug": s["slug"], "work": "work:ber",
               "layout": "by-perek", "en_title": s["title"], "he_title": "", "category_path": ["Talmud"]}
              for s in rec["scopes"]]
    (data / "cards.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cards))
    (snap / "schemas" / "Ber.json").write_text(json.dumps(inp.schema, ensure_ascii=False), encoding="utf-8")
    (snap / "links" / "links0.csv").write_text("Citation 1,Citation 2,Conection Type,Text 1,Text 2,Category 1,"
                                               "Category 2\n", encoding="utf-8")
    links.build(snap, {"Ber"}, index / "links.sqlite", report=lambda m: None)
    kw.build(data, index, workers=0, report=lambda m: None)
    return registry.Service(data, index, snapshot=snap)


@pytest.mark.parametrize("query,ref,kind", [
    ("Ber 2a", "Ber 2a", "section"), ("Ber 2b:1-2", "Ber 2b:1-2", "section"), ("Ber 2b:3-3", "Ber 2b:3-3", "section"),
    ("Ber 2b:2", "Ber 2b:2", "segment"), ("Ber 2b", "Ber 2b", "section"),
])
def test_resolve_ref_with_amud_nodes(service, query, ref, kind):
    got = service.call("resolve_ref", {"query": query})
    assert (got["ref"], got["type"]) == (ref, kind)


def test_a_shared_amud_reads_whole_and_in_parts(service):
    got = service.call("resolve_ref", {"query": "Ber 2b"})
    assert (got["start"], got["end"]) == ("Ber 2b:1", "Ber 2b:3")          # lines, not the range nodes
    whole = service.call("get_content", {"ref": "Ber 2b"})["text"]
    assert all(w in whole for w in ("גימל", "דלת", "הא"))
    first = service.call("get_content", {"ref": "Ber 2b:1-2"})["text"]
    assert "דלת" in first and "הא " not in first


def test_get_structure_walks_perek_amud_line(service):
    top = service.call("get_structure", {"scope": "ber--chapter-1-one"})
    assert [c["ref"] for c in top["children"]] == ["Ber 2a", "Ber 2b:1-2"]
    assert [c["children"] for c in top["children"]] == [2, 2] and all(c["label"] for c in top["children"])
    down = service.call("get_structure", {"scope": "ber--chapter-1-one", "node": "Ber 2b:1-2"})
    assert [c["ref"] for c in down["children"]] == ["Ber 2b:1", "Ber 2b:2"]
    plain = service.call("get_structure", {"scope": "ber--chapter-1-one", "node": "Ber 2b"})
    assert [c["ref"] for c in plain["children"]] == ["Ber 2b:1", "Ber 2b:2"]


def test_swap_keeps_answers_and_repacks_unanswered_perek_rows(monkeypatch, tmp_path):
    data, staging = tmp_path / "data", tmp_path / "staging"
    scopes = data / "scopes"
    build(monkeypatch, staging)
    with monkeypatch.context() as m:
        m.setattr(gen, "add_amud_level", lambda node, amuds: None)
        build(monkeypatch, scopes)
    refs = []
    for n, slug in enumerate(("ber--chapter-1-one", "ber--chapter-2-two")):
        nodes = sw.tree_nodes(scopes, slug)
        ref = next(iter(nodes))
        rows = [{"ref": ref, "children": [{"ref": c} for c in sw.child_refs(nodes[ref])], "notes": []}]
        sdir = data / "shards" / slug
        sdir.mkdir(parents=True)
        (sdir / "1.in.json").write_text(json.dumps({"scope": slug, "shard": 1, "level": 1,
                                                     "notes_sha": js.notes_sha(rows), "rows": rows}))
        if not n:          # only the first perek has its answer
            (sdir / "1.out.json").write_text(json.dumps({"rows": [{"ref": ref, "summary": "S"}]}))
        refs.append(ref)
    got = sw.swap(data, staging, tmp_path / "backup", cards=False)
    assert (got["summaries_kept"], got["summaries_invalidated"], got["errors"]) == (1, 0, 0)
    assert (data / "shards" / "ber--chapter-1-one" / "1.out.json").exists()
    assert not (data / "shards" / "ber--chapter-2-two" / "1.in.json").exists()
    assert "Ber 2a" in sw.tree_nodes(scopes, "ber--chapter-1-one")


def test_level_audit_names_the_missing_level_and_takes_documented_exceptions(monkeypatch, tmp_path):
    inp = tractate()
    levels = cov.schema_levels(inp.schema)
    assert levels == {"Ber": ["Talmud", "Integer"]}
    inp.schema["schema"]["sectionNames"] = ["Daf", "Line"]
    levels = cov.schema_levels(inp.schema)
    for name, patch in (("flat", True), ("amud", False)):
        with monkeypatch.context() as m:
            if patch:
                m.setattr(gen, "add_amud_level", lambda node, amuds: None)
            _, _, rec = build(m, tmp_path / name)
        missing, wide = cov.work_levels(tmp_path / name, rec, levels)
        assert missing == ({"Daf": (3, "Ber 2a")} if patch else {}) and wide == []
    monkeypatch.setattr(cov, "WIDE_SECTION", 1)
    _, wide = cov.work_levels(tmp_path / "amud", rec, levels)
    assert ("Ber 2a", 2) in wide
    cfg = tmp_path / "level-exceptions.json"
    cfg.write_text(json.dumps({"works": {"Ber": {"Daf": "why"}}}))
    assert cov.level_exceptions(tmp_path) == {"Ber": {"Daf": "why"}}
    snap = tmp_path / "snap" / "schemas"
    snap.mkdir(parents=True)
    (snap / "Ber.json").write_text(json.dumps(inp.schema, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "scopes").symlink_to(tmp_path / "flat")
    work = {"title": "Ber", "hebrew": {"source": "x"}, "english": {"source": "x"}}
    got = cov.level_checks(tmp_path, [work], {}, snap.parent)
    assert [(e["work"], e["level"], e["sections"]) for e in got["missing"]] == [("Ber", "Daf", 3)]
    got = cov.level_checks(tmp_path, [work], {"Ber": {"Daf": "why"}}, snap.parent)
    assert not got["missing"] and got["documented"][0]["reason"] == "why"
