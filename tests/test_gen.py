import json

import pytest

from corpus import gen, split as sp, validate as val
from corpus.split import Node


def mk_inputs(title, schema_node, he, en, **top):
    schema = {"title": title, "heTitle": top.pop("heTitle", "כותרת"), "schema": schema_node, **top}
    work = {"title": title, "hebrew": {"versionTitle": "HeV", "path": "x"}, "english": {"path": "y"}}
    return gen.Inputs(work, schema, he, en, {"hebrew": "a", "english": "b", "schema": "c"}, "HeV", "merged")


def jagged(depth, types, **kw):
    return {"nodeType": "JaggedArrayNode", "depth": depth, "addressTypes": types, **kw}


def refs(root):
    return [(n.ref, lv) for n, lv in sp.walk(root)]


# ---------------------------------------------------------------- cleaning and escapes

def test_footnote_stripping_nested_and_markup():
    raw = ('Hello<sup class="footnote-marker">1</sup><i class="footnote">see <i>this</i> note</i> world'
           '<br>next &amp; <b>bold</b>&nbsp;end')
    assert gen.clean_text(raw) == "Hello world next & bold end"


def test_clean_text_empty_and_whitespace():
    assert gen.clean_text(None) == ""
    assert gen.clean_text("  <br> \n ") == ""
    assert gen.clean_text("a b\t\tc") == "a b c"


@pytest.mark.parametrize("line", ["---", "===", "-", "**bold**", "**a** and **b**", "# not a heading", "#tag",
                                  "```python", "~~~", "####### seven"])
def test_banned_lines_are_escaped(line):
    out = gen.escape_body(line)
    assert out == "\\" + line
    assert not gen.needs_escape(out)


@pytest.mark.parametrize("line", ["plain text", "a -- b", "text **bold** more", "1. # inside", "**"])
def test_ordinary_lines_untouched(line):
    assert gen.escape_body(line) == line


def test_hebrew_numerals_and_labels():
    assert [gen.hebrew_numeral(n) for n in (1, 15, 16, 30, 119, 400, 500)] == ["א׳", "ט״ו", "ט״ז", "ל׳", "קי״ט", "ת׳", "ת״ק"]
    assert [gen.label("Talmud", i)[0] for i in range(4)] == ["1a", "1b", "2a", "2b"]
    assert gen.label("Talmud", 2)[1] == "ב׳ א"
    assert gen.label("Pasuk", 0) == ("1", "א׳")


# ---------------------------------------------------------------- trees

def test_jagged_array_genesis_like():
    he = [["א", "ב"], [], ["ג"]]
    en = [["a", ""], [], []]
    inp = mk_inputs("Gen", jagged(2, ["Perek", "Pasuk"]), he, en)
    root, w = gen.build_tree(inp)
    assert refs(root) == [("Gen", 1), ("Gen 1", 2), ("Gen 1:1", 3), ("Gen 1:2", 3), ("Gen 3", 2), ("Gen 3:1", 3)]
    leaf = root.kids[0].kids[0]
    assert leaf.leaf and (leaf.he, leaf.en) == ("א", "a")
    assert root.kids[0].kids[1].en == "" and root.kids[0].kids[1].he == "ב"      # one-language leaf
    assert (root.n, root.he_chars, root.en_chars) == (6, 3, 1)
    assert root.kids[0].kids[0].he_ref == "כותרת א׳:א׳"


def test_empty_segments_dropped():
    inp = mk_inputs("T", jagged(1, ["Integer"]), ["", "  <br> ", "x"], ["", "", ""])
    root, _ = gen.build_tree(inp)
    assert refs(root) == [("T", 1), ("T 3", 2)]


def test_talmud_amud_indexing():
    he = [[], [], ["l1", "l2"], ["m1"]]
    inp = mk_inputs("Ber", jagged(2, ["Talmud", "Integer"]), he, [])
    root, _ = gen.build_tree(inp)
    assert refs(root) == [("Ber", 1), ("Ber 2a", 2), ("Ber 2a:1", 3), ("Ber 2a:2", 3), ("Ber 2b", 2), ("Ber 2b:1", 3)]
    assert root.kids[0].he_ref == "כותרת ב׳ א"


def test_commentary_depth3_keeps_levels_and_marks_anchors():
    he = [[["c1", "c2"], [], ["c3"]], [["c4"]]]
    inp = mk_inputs("Rashi on X", jagged(3, ["Perek", "Pasuk", "Integer"]), he, [], dependence="Commentary")
    root, _ = gen.build_tree(inp)
    got = refs(root)
    assert got[:6] == [("Rashi on X", 1), ("Rashi on X 1", 2), ("Rashi on X 1:1", 3), ("Rashi on X 1:1:1", 4),
                       ("Rashi on X 1:1:2", 4), ("Rashi on X 1:3", 3)]
    anchors = [n.ref for n, _ in sp.walk(root) if n.anchor]
    assert anchors == ["Rashi on X 1:1", "Rashi on X 1:3", "Rashi on X 2:1"]
    assert not root.kids[0].anchor and not root.kids[0].kids[0].kids[0].anchor
    assert root.resv == 0                      # anchors and tiny nodes get no summaries


def test_non_commentary_depth3_has_no_anchor():
    inp = mk_inputs("L", jagged(3, ["Perek", "Pasuk", "Integer"]), [[["a"]]], [])
    root, _ = gen.build_tree(inp)
    assert not any(n.anchor for n, _ in sp.walk(root))


def test_schema_node_with_default_node_and_comma_refs():
    schema = {"nodeType": "SchemaNode", "nodes": [
        jagged(1, ["Integer"], key="Intro", titles=[{"lang": "en", "text": "Intro", "primary": True},
                                                   {"lang": "he", "text": "הקדמה", "primary": True}]),
        {"nodeType": "SchemaNode", "key": "Part", "titles": [{"lang": "en", "text": "Part", "primary": True},
                                                             {"lang": "he", "text": "חלק", "primary": True}],
         "nodes": [jagged(2, ["Perek", "Pasuk"], key="Law", titles=[{"lang": "en", "text": "Law", "primary": True},
                                                                    {"lang": "he", "text": "דין", "primary": True}])]},
        jagged(1, ["Integer"], key="default", default=True),
    ]}
    he = {"Intro": ["i1"], "Part": {"Law": [["p"]]}, "": ["d1", "d2"]}
    en = {"Intro": ["I1"]}
    root, _ = gen.build_tree(mk_inputs("Work", schema, he, en))
    assert refs(root) == [("Work", 1), ("Work, Intro", 2), ("Work, Intro 1", 3), ("Work, Part", 2),
                          ("Work, Part, Law", 3), ("Work, Part, Law 1", 4), ("Work, Part, Law 1:1", 5),
                          ("Work 1", 2), ("Work 2", 2)]
    assert root.kids[0].he_ref == "כותרת, הקדמה"
    assert root.kids[1].kids[0].kids[0].kids[0].he_ref == "כותרת, חלק, דין א׳:א׳"
    assert root.kids[0].kind == "schema" and root.kids[3].kind == "seq"


def test_empty_schema_sections_are_pruned_and_empty_work_is_stub():
    schema = {"nodeType": "SchemaNode", "nodes": [jagged(1, ["Integer"], key="A", titles=[
        {"lang": "en", "text": "A", "primary": True}])]}
    root, _ = gen.build_tree(mk_inputs("W", schema, {"A": []}, {}))
    assert refs(root) == [("W", 1)]
    res = gen.plan_work({"title": "W"}, inp=mk_inputs("W", schema, {"A": []}, {}))
    assert res["stub"] and len(res["scopes"]) == 1


def test_text_at_a_position_with_deeper_segments_keeps_the_deeper_and_warns():
    inp = mk_inputs("W", jagged(2, ["Integer", "Integer"]), ["flat", ["x"]], [["deep"], []])
    root, warnings = gen.build_tree(inp)
    assert [r for r, _ in refs(root)] == ["W", "W 1", "W 1:1", "W 2", "W 2:1"]
    assert warnings and "W 1" in warnings[0]


# ---------------------------------------------------------------- by-perek

def talmud_with_chapters():
    he = [[], [], ["a1", "a2"], ["b1"], ["c1", "c2"]]
    alt = {"Chapters": {"nodes": [
        {"nodeType": "ArrayMapNode", "wholeRef": "Ber 2a:1-2b:1", "titles": [
            {"lang": "en", "text": "Chapter 1; One", "primary": True}, {"lang": "he", "text": "אחד", "primary": True}]},
        {"nodeType": "ArrayMapNode", "wholeRef": "Ber 3a:1-3a:2", "titles": [
            {"lang": "en", "text": "Chapter 2; Two", "primary": True}, {"lang": "he", "text": "שנים", "primary": True}]},
    ]}}
    return mk_inputs("Ber", jagged(2, ["Talmud", "Integer"]), he, [], alts=alt)


def test_by_perek_tree_same_leaf_refs():
    inp = talmud_with_chapters()
    root, w = gen.build_tree(inp)
    pr = gen.build_perek_tree(inp, root, w)
    assert [r for r, _ in refs(pr)] == ["Ber", "Chapter 1; One (Ber 2a:1-2b:1)", "Ber 2a:1", "Ber 2a:2", "Ber 2b:1",
                                        "Chapter 2; Two (Ber 3a:1-3a:2)", "Ber 3a:1", "Ber 3a:2"]
    leaves = lambda r: [n.ref for n, _ in sp.walk(r) if n.leaf]
    assert leaves(pr) == leaves(root)


def test_parse_range_forms():
    assert gen.parse_range("T 2a:1-13a:15") == ((2, 1), (24, 15))
    assert gen.parse_range("T 71a:1-5") == ((140, 1), (140, 5))
    assert gen.parse_range("T 30b:1") == ((59, 1), (59, 1))
    assert gen.parse_range("T 2a-4b") == ((2, 1), (7, 10 ** 9))
    assert gen.parse_range("T garbage") is None


# ---------------------------------------------------------------- split rule

def test_split_caps_stay_as_planned():
    assert (sp.MAX_DEPTH, sp.MAX_NODES, sp.MAX_OUTLINE_TOKENS) == (6, 4000, 40000)
    assert sp.ratios()["he_voc"] > 0


def test_genesis_sized_work_is_one_scope():
    he = [[f"v{c}{v}" for v in range(30)] for c in range(50)]
    root, _ = gen.build_tree(mk_inputs("Genesis", jagged(2, ["Perek", "Pasuk"]), he, []))
    scopes = sp.plan(root, "genesis")
    assert [s.slug for s in scopes] == ["genesis"] and not scopes[0].over


def test_numbered_chapters_pack_into_contiguous_ranges(monkeypatch):
    monkeypatch.setattr(sp, "MAX_NODES", 30)
    he = [[f"v{c}{v}" for v in range(9)] for c in range(10)]      # 10 chapters x (1 + 9) + root = 101 nodes
    root, _ = gen.build_tree(mk_inputs("Big", jagged(2, ["Siman", "Seif"]), he, []))
    scopes = sp.plan(root, "big")
    assert all(not s.over and s.node.n <= 30 for s in scopes)
    names = [s.slug for s in scopes]
    assert names[0] == "big--1-to-2" and names[-1].startswith("big--")
    covered = [leaf.ref for s in scopes for leaf, _ in sp.walk(s.node) if leaf.leaf]
    assert covered == [n.ref for n, _ in sp.walk(root) if n.leaf]      # every segment exactly once, in order
    assert all(s.node.ref.startswith("Big ") for s in scopes)


def test_named_sections_split_one_child_each_and_depth_cap(monkeypatch):
    schema = {"nodeType": "SchemaNode", "nodes": [
        jagged(1, ["Integer"], key=k, titles=[{"lang": "en", "text": k, "primary": True}]) for k in ("A", "B")]}
    he = {"A": ["a1", "a2"], "B": ["b1"]}
    root, _ = gen.build_tree(mk_inputs("W", schema, he, {}))
    monkeypatch.setattr(sp, "MAX_DEPTH", 2)
    scopes = sp.plan(root, "w")
    assert [s.slug for s in scopes] == ["w--a", "w--b"]
    assert [s.node.ref for s in scopes] == ["W, A", "W, B"]


def test_talmud_over_cap_splits_per_perek_not_per_amud(monkeypatch):
    inp = talmud_with_chapters()
    root, w = gen.build_tree(inp)
    pr = gen.build_perek_tree(inp, root, w)
    monkeypatch.setattr(sp, "MAX_NODES", 6)
    scopes = sp.plan(root, "ber", pr)
    assert [s.slug for s in scopes] == ["ber--chapter-1-one", "ber--chapter-2-two"]
    assert scopes[0].node.ref == "Chapter 1; One (Ber 2a:1-2b:1)"


def test_talmud_that_fits_gets_both_layouts():
    inp = talmud_with_chapters()
    root, w = gen.build_tree(inp)
    pr = gen.build_perek_tree(inp, root, w)
    assert [(s.slug, s.layout) for s in sp.plan(root, "ber", pr)] == [("ber", "default"), ("ber-by-perek", "by-perek")]


def test_a_single_segment_is_never_split(monkeypatch):
    monkeypatch.setattr(sp, "MAX_NODES", 1)
    root, _ = gen.build_tree(mk_inputs("W", jagged(1, ["Integer"]), ["a", "b"], []))
    scopes = sp.plan(root, "w")
    assert [s.node.n for s in scopes] == [1, 1] and all(not s.over for s in scopes)


def test_outline_cap_counts_tokens_and_summary_reserve(monkeypatch):
    he = [["x " * 400] * 3]
    root, _ = gen.build_tree(mk_inputs("W", jagged(2, ["Perek", "Pasuk"]), he, []))
    assert root.resv == 2      # book and chapter each hold >= 400 tokens, leaves are not internal
    base = sp.count_tokens(sp.outline_text(root))
    assert sp.outline_tokens(root) == base + 2 * sp.SUMMARY_RESERVE


# ---------------------------------------------------------------- render, sidecar, files

def test_render_tiling_and_escape(tmp_path):
    he = [["---", "normal he"], ["**bold**"]]
    en = [["= x", "# note"], ["ok"]]
    inp = mk_inputs("Doc", jagged(2, ["Perek", "Pasuk"]), he, en)
    root, _ = gen.build_tree(inp)
    md, rows = gen.render(root, "HeV", "merged", "s" * 64)
    lines = md.split("\n")
    assert lines[0] == "# Doc" and md.endswith("\n")
    assert rows[0]["line_start"] == 1 and rows[0]["line_end"] == len(lines) - 1
    assert "\\---" in lines and "\\**bold**" in lines and "\\# note" in lines and "= x" in lines
    leaves = [r for r in rows if r["leaf"]]
    assert rows[0]["he_chars"] == sum(r["he_chars"] for r in leaves)
    p = tmp_path / "doc.md"
    p.write_text(md, encoding="utf-8")
    (tmp_path / "doc.sidecar.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    assert [str(v) for v in val.validate_file(p)] == []


def test_write_work_files_scopes_json_and_resume_cleanup(tmp_path):
    he = [[f"v{c}{v}" for v in range(5)] for c in range(4)]
    inp = mk_inputs("Written Work", jagged(2, ["Perek", "Pasuk"]), he, [["e"]])
    res = gen.plan_work(inp.work, inp=inp)
    data = gen.write_work(res, tmp_path)
    assert data["slug"] == "written-work" and not data["stub"] and data["unsplit"]["nodes"] == 25
    s = data["scopes"][0]
    assert (tmp_path / s["file"]).exists() and (tmp_path / s["sidecar"]).exists()
    assert s["max_leaf"]["ref"] == "Written Work 1:1"
    assert val.validate_file(tmp_path / s["file"]) == []
    assert gen.read_scopes_json(tmp_path, "written-work")["work"] == "Written Work"


def test_stub_scope_is_a_valid_heading_only_file(tmp_path):
    inp = mk_inputs("Empty Work", jagged(1, ["Integer"]), None, None)
    res = gen.plan_work(inp.work, inp=inp)
    data = gen.write_work(res, tmp_path)
    assert data["stub"] is True
    f = tmp_path / data["scopes"][0]["file"]
    assert f.read_text(encoding="utf-8") == "# Empty Work\n\n"
    assert val.validate_file(f) == []


def test_slug_rules():
    assert sp.slugify("Mishneh Torah, Prayer and the Priestly Blessing") == "mishneh-torah-prayer-and-the-priestly-blessing"
    assert sp.slugify("Sha'ar HaGemul") == "sha-ar-hagemul"
    assert sp.slugify("Chapter 1; MeEimatai") == "chapter-1-meeimatai"
    assert sp.slugify("2a:1".replace(":", ".")) == "2a.1"
    assert sp.slugify("אאא").startswith("x-")
    assert len(sp.cap_slug("a" * 300)) <= sp.MAX_SLUG


def test_refs_are_stripped_so_heading_equals_sidecar_ref():
    n = Node(ref="Siddur, Additional Prayers ", he_ref=" x ")
    assert (n.ref, n.he_ref) == ("Siddur, Additional Prayers", "x")


def test_tok_est_floors_so_the_summary_threshold_agrees_with_the_validator():
    leaf = Node(ref="W 1", leaf=True, he="", en="y" * int(4.23 * 399.6))
    root = Node(ref="W", kind="root", kids=[leaf])
    sp.finalize_tree(root)
    _, rows = gen.render(root, "v", "merged", "s" * 64)
    assert 399 <= root.tok < 400 and rows[0]["tok_est"] == 399 and root.resv == 0
    assert val.sidecar_outline_tokens(rows) == sp.outline_tokens(root)


def test_unreadable_schema_of_a_textless_work_becomes_a_stub(tmp_path):
    (tmp_path / "schemas").mkdir()
    (tmp_path / "schemas" / "Sheet.json").write_text("")
    work = {"title": "Sheet", "hebrew": {"versionTitle": "<none>", "path": None},
            "english": {"path": None}}
    inp = gen.load_inputs(work, tmp_path, manifest={"files": {}})
    res = gen.plan_work(work, inp=inp)
    assert res["stub"] and len(res["scopes"]) == 1
    work["english"]["path"] = "json/x.json"
    with pytest.raises(ValueError):
        gen.load_inputs(work, tmp_path, manifest={"files": {}})


def test_sibling_nodes_with_one_title_keep_the_first_and_warn():
    t = lambda n: [{"lang": "en", "text": n, "primary": True}]
    schema = {"nodeType": "SchemaNode", "nodes": [
        jagged(1, ["Integer"], key="Arvit", titles=t("Arvit")), jagged(1, ["Integer"], key="Arvit", titles=t("Arvit"))]}
    root, warnings = gen.build_tree(mk_inputs("Siddur", schema, {"Arvit": ["x"]}, {}))
    assert [r for r, _ in refs(root)] == ["Siddur", "Siddur, Arvit", "Siddur, Arvit 1"]
    assert warnings and "same title" in warnings[0]


def test_text_dict_is_keyed_by_primary_title_with_schema_key_as_fallback_and_lost_keys_warn():
    t = lambda n: [{"lang": "en", "text": n, "primary": True}]
    schema = {"nodeType": "SchemaNode", "nodes": [
        jagged(1, ["Integer"], key="part1", titles=t("Part I; Name")),
        jagged(1, ["Integer"], key="b", titles=t("Part B"))]}
    root, warnings = gen.build_tree(mk_inputs("Tanya", schema, {"Part I; Name": ["x"], "b": ["y"], "Stray": ["z"]}, {}))
    assert [r for r, _ in refs(root)] == ["Tanya", "Tanya, Part I; Name", "Tanya, Part I; Name 1", "Tanya, Part B",
                                          "Tanya, Part B 1"]
    assert len(warnings) == 1 and "Stray" in warnings[0]
