import json
import re

import pytest

from corpus import gen, split as sp, validate as val
from corpus.split import Node
from spi.cli import main

BAD = __import__("pathlib").Path(__file__).parent / "fixtures" / "bad"

# fixture -> rules it must raise (it may raise more, as a bold line also confuses the parser)
EXPECT = {
    "first-line": {"first-line"},
    "level-jump": {"level-jump"},
    "depth": {"depth"},
    "setext": {"setext"},
    "bold-line": {"bold-line", "parser-mismatch"},
    "hash-line": {"hash-line"},
    "fence": {"fence"},
    "tiling": {"tiling"},
    "unknown-ref": {"unknown-ref"},
    "duplicate-ref": {"duplicate-ref"},
    "sidecar-missing": {"sidecar-missing"},
}


def good_scope(tmp_path, name="good", n_leaves=2, **leaf_kw):
    leaves = [Node(ref=f"Good Work 1:{i + 1}", kind="seq", leaf=True, he="שלום", en="Hello", **leaf_kw)
              for i in range(n_leaves)]
    root = Node(ref="Good Work", kind="root", kids=[Node(ref="Good Work 1", kids=leaves)])
    sp.finalize_tree(root)
    md, rows = gen.render(root, "HeV", "merged", "0" * 64)
    (tmp_path / f"{name}.md").write_text(md, encoding="utf-8")
    (tmp_path / f"{name}.sidecar.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    return tmp_path / f"{name}.md", rows


def test_good_scope_is_clean(tmp_path):
    p, _ = good_scope(tmp_path)
    assert val.validate_file(p) == []


@pytest.mark.parametrize("rule", sorted(EXPECT))
def test_each_rule_has_a_fixture_that_trips_it(rule):
    rules = {v.rule for v in val.validate_file(BAD / f"{rule}.md")}
    assert EXPECT[rule] <= rules
    if rule not in ("bold-line", "first-line", "level-jump"):
        assert rules == EXPECT[rule]


def test_setext_cli_exit_3_and_rule_line(capsys):
    assert main(["validate", str(BAD / "setext.md")]) == 3
    out = capsys.readouterr().out
    assert re.search(r"rule: setext .*setext\.md:9:", out)


def test_clean_cli_exit_0(tmp_path, capsys):
    p, _ = good_scope(tmp_path)
    assert main(["validate", str(p)]) == 0
    assert "ok: 1 file(s)" in capsys.readouterr().out


def test_crash_is_not_exit_3(tmp_path):
    with pytest.raises(FileNotFoundError):
        main(["validate", str(tmp_path / "missing.md")])


def test_node_cap(tmp_path):
    p, rows = good_scope(tmp_path, n_leaves=sp.MAX_NODES)      # 4,002 nodes
    rules = {v.rule for v in val.validate_file(p)}
    assert "node-cap" in rules


def test_outline_cap(tmp_path, monkeypatch):
    p, rows = good_scope(tmp_path, n_leaves=50)
    assert val.validate_file(p) == []
    monkeypatch.setattr(sp, "MAX_OUTLINE_TOKENS", 100)
    assert "outline-cap" in {v.rule for v in val.validate_file(p)}


def test_outline_reserve_counts_summarised_internal_nodes_only():
    base = [{"ref": "W", "level": 1, "leaf": False, "he_chars": 5000, "en_chars": 0, "tok_est": 900},
            {"ref": "W 1", "level": 2, "leaf": False, "anchor": True, "he_chars": 5000, "en_chars": 0, "tok_est": 900},
            {"ref": "W 1:1", "level": 3, "leaf": True, "he_chars": 5000, "en_chars": 0, "tok_est": 900}]
    text_tokens = sp.count_tokens("W\n  W 1\n    W 1:1")
    assert val.sidecar_outline_tokens(base) == text_tokens + sp.SUMMARY_RESERVE


def test_parser_mismatch_detected_when_sidecar_lacks_a_node(tmp_path):
    p, rows = good_scope(tmp_path)
    side = p.with_name("good.sidecar.jsonl")
    side.write_text("".join(json.dumps(r) + "\n" for r in rows[:-1]))
    rules = {v.rule for v in val.validate_file(p)}
    assert "parser-mismatch" in rules and "tiling" in rules


def test_scope_with_range_and_perek_headings_is_known(tmp_path):
    (tmp_path / "w.scopes.json").write_text(json.dumps({"work": "W"}))
    assert val.known_ref("W 1-3", "W") and val.known_ref("W, Part 1:2", "W")
    assert val.known_ref("Chapter 1; One (W 2a:1-3b:4)", "W")
    assert not val.known_ref("Other 1", "W") and not val.known_ref("", "W")


def test_list_mode_counts_and_exit(tmp_path):
    # one covered work (valid), one stub-like covered work, one with nothing generated
    inp = lambda t, he: gen.Inputs({"title": t, "hebrew": {"versionTitle": "v", "path": "x"}, "english": {"path": None}},
                                   {"title": t, "heTitle": "", "schema": {"nodeType": "JaggedArrayNode", "depth": 1,
                                                                          "addressTypes": ["Integer"]}},
                                   he, None, {"hebrew": "a", "english": None, "schema": "c"}, "v", None)
    for t, he in (("Alpha", ["x"]), ("Beta", None)):
        i = inp(t, he)
        gen.write_work(gen.plan_work(i.work, inp=i), tmp_path)
    works = [{"title": "Alpha"}, {"title": "Beta"}, {"title": "Gamma"}]
    r = val.validate_list(works, tmp_path)
    assert (r["works"], r["scopes"], r["failed"], r["uncovered"]) == (3, 2, 0, 1)
    assert r["uncovered_titles"] == ["Gamma"]


def test_perek_heading_may_spell_the_work_differently():
    assert val.known_ref("Chapter 1 (Rif Taanit 1a:1-5b:7)", "Rif Ta'anit")
    assert not val.known_ref("Chapter 1 (Rif Berakhot 1a:1-5b:7)", "Rif Ta'anit")
