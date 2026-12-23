import hashlib
import json

import pytest

from corpus import fill as fl
from corpus import gen
from corpus import split as sp
from index import scopes as ix
from scripts import main_text as mt

SCHEMA = {"title": "Test Work", "heTitle": "עבודה",
          "schema": {"nodeType": "JaggedArrayNode", "depth": 2, "addressTypes": ["Perek", "Integer"]}}
PRE = "json/T/Test Work/"


def version(name, primary=True, priority=""):
    return {"versionTitle": name, "isPrimary": primary, "priority": priority}


@pytest.fixture
def export(tmp_path, monkeypatch):
    """put(rel, text, versionTitle) writes an export file into the cache; build(work) returns (scopes.json, md, rows)."""
    cache, snap, out = tmp_path / "cache", tmp_path / "snap", tmp_path / "out"
    fills = tmp_path / "fills.json"
    fills.write_text(json.dumps({"works": {}, "files": {}}))
    monkeypatch.setenv("SPI_MERGED_CACHE", str(cache))
    monkeypatch.setenv("SPI_FILLS", str(fills))
    monkeypatch.setattr(mt, "DEFAULT_DEST", snap)

    def put(rel, text, name="merged", **extra):
        p = cache / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"text": text, "versionTitle": name, **extra}, ensure_ascii=False), encoding="utf-8")

    def build(work, cfg):
        fills.write_text(json.dumps(cfg, ensure_ascii=False))
        gen.generate_work(work, out, snap, {"files": {}}, force=True)
        slug = gen.work_slug("Test Work")
        rows = [json.loads(x) for x in (out / f"{slug}.sidecar.jsonl").read_text("utf-8").splitlines()]
        return json.loads((out / f"{slug}.scopes.json").read_text("utf-8")), (out / f"{slug}.md").read_text("utf-8"), rows

    schema = cache / "schemas" / "Test_Work.json"
    schema.parent.mkdir(parents=True)
    schema.write_text(json.dumps(SCHEMA, ensure_ascii=False), encoding="utf-8")
    return put, build


def new_work():
    return {"title": "Test Work", "prefix": PRE, "categories": ["T"],
            "hebrew": {"path": PRE + "Hebrew/old.json", "versionTitle": "old", "source": "pinned", "exists": True},
            "english": {"path": PRE + "English/merged.json", "source": "merged"}}


def test_an_english_original_comes_first_and_the_hebrew_translation_second(export):
    put, build = export
    put(PRE + "English/Original.json", [["To begin", "And on"]], "Original")
    put(PRE + "English/merged.json", [["To begin", "And on"]])
    put(PRE + "Hebrew/merged.json", [["להתחיל", "ועוד"]])
    work, cfg = new_work(), {"works": {"Test Work": {"hebrew": {"path": "x", "sha256": "y"}}}, "files": {}}
    mt.correct(work, {"main": "English/Original.json", "lang": "en", "second": "Hebrew/merged.json",
                      "second_lang": "he"}, cfg)
    assert cfg["works"] == {}
    rec, md, rows = build(work, cfg)
    assert md.index("To begin") < md.index("להתחיל")
    assert (rec["he_version"], rec["main_lang"], rec["other_lang"]) == ("Original", "en", "he")
    card = ix.work_card(work, SCHEMA, {}, rec, [], {})
    assert card["languages"] == ["en", "he"]


def test_a_hebrew_work_keeps_its_record_without_language_fields(export):
    put, build = export
    put(PRE + "Hebrew/old.json", [["אחד"]], "old")
    put(PRE + "English/merged.json", [["one"]])
    rec, _, _ = build(new_work(), {"works": {}, "files": {}})
    assert "main_lang" not in rec
    assert ix.work_card(new_work(), SCHEMA, {}, rec, [], {})["languages"] == ["he", "en"]


def test_named_versions_fill_in_order_and_each_passage_names_its_own(export):
    put, build = export
    put(PRE + "English/merged.json", [["one"]])
    put(PRE + "Hebrew/A.json", [["אחד", "", ""]], "A")
    put(PRE + "Hebrew/B.json", [["לא", "שתים", ""]], "B")
    put(PRE + "Hebrew/C.json", [["לא", "לא", "שלש"]], "C")
    put(PRE + "Hebrew/D.json", [["לא", "לא", "לא"]], "D")
    work, cfg = new_work(), {"works": {}, "files": {}}
    mt.correct(work, {"main": "Hebrew/A.json", "fills": ["Hebrew/B.json", "Hebrew/C.json", "Hebrew/D.json"]}, cfg)
    assert [p["version"] for p in cfg["works"]["Test Work"]["hebrew"]] == ["B", "C"]     # D adds nothing
    rec, md, rows = build(work, cfg)
    assert [r["he_version"] for r in rows if r["leaf"]] == ["A", "B", "C"]
    assert [f["added"] for f in rec["fills"]["hebrew"]] == [1, 1]


def test_fills_join_the_source_hash_one_by_one():
    shas = {"hebrew": "h", "english": None, "schema": "s"}
    one, two = {"sha256": "1"}, {"sha256": "2"}
    old = hashlib.sha256("h|-|s|fill-hebrew:1".encode()).hexdigest()
    assert gen.source_hash(shas, {"hebrew": one}) == gen.source_hash(shas, {"hebrew": [one]}) == old
    assert gen.source_hash(shas, {"hebrew": [one, two]}) != old


def test_an_english_main_text_is_not_repeated():
    work = new_work()
    work["hebrew"]["path"] = PRE + "English/Book.json"
    cfg = {"works": {"Test Work": {"english": {"path": "x", "sha256": "y"}}}}
    assert mt.once(work, cfg) and not mt.once(work, cfg)
    assert cfg["works"]["Test Work"] == {}
    assert work["english"] == {"path": None, "source": "none"} and work["hebrew"]["lang"] == "en"
    assert not mt.once(new_work(), cfg)


def test_each_text_is_rated_by_its_language():
    r = sp.ratios()
    assert sp.est_text_tokens("עברית", "word") == pytest.approx(5 / r["he_unvoc"] + 4 / r["en"])
    assert sp.est_text_tokens("", quoting := "quotes עִבְרִית") == pytest.approx(len(quoting) / r["en"])
    assert sp.est_text_tokens("quotes עב", "עברית", ("de", "he")) == pytest.approx(9 / r["en"] + 5 / r["he_unvoc"])


def test_a_changed_language_makes_the_work_stale(export, tmp_path):
    put, build = export
    put(PRE + "Hebrew/old.json", [["one"]], "old")
    work = new_work()
    work["english"] = {"path": None, "source": "none"}
    build(work, {"works": {}, "files": {}})
    args = (tmp_path / "out", tmp_path / "snap", {"files": {}})
    assert gen.is_current(work, *args)
    work["hebrew"]["lang"] = "en"
    assert not gen.is_current(work, *args)


def test_a_merged_second_text_that_holds_the_main_version_is_found(export):
    put, _ = export
    work = new_work()
    work["hebrew"].update(path=PRE + "English/G.json", versionTitle="German [de]", lang="de")
    assert mt.offline_findings(work, {"works": {}}) == [("not checked", PRE + "English/merged.json")]
    put(PRE + "English/merged.json", [["x"]], versions=[["Levy", ""], ["German [de]", ""]])
    assert mt.offline_findings(work, {"works": {}}) == [("twice", PRE + "English/merged.json")]
    put(PRE + "English/merged.json", [["x"]], versions=[["Levy", ""]])
    assert mt.offline_findings(work, {"works": {}}) == []


def test_machine_text_inside_a_merged_fill_is_found_and_a_missing_one_is_not_passed(export):
    put, _ = export
    rel = PRE + "Hebrew/merged.json"
    cfg = {"works": {"Test Work": {"hebrew": {"path": rel, "sha256": "y"}}}}
    assert mt.offline_findings(new_work(), cfg) == [("not checked", rel)]
    put(rel, [["x"]], versions=[["AI Translation", "g"]])
    assert [k for k, _ in mt.offline_findings(new_work(), cfg)] == ["machine"]


@pytest.mark.parametrize("refs, shown, finding", [
    ([], None, "not checked"), (["r"], None, "not checked"), (["r"], {}, "not checked"),
    (["r"], {"versions": [version("B")]}, "other first"), (["r"], {"versions": [version("old")]}, "")])
def test_a_tie_that_could_not_be_looked_up_does_not_pass(monkeypatch, refs, shown, finding):
    monkeypatch.setattr(mt, "sample_refs", lambda title: refs)
    monkeypatch.setattr(mt, "ask", lambda p: [version("old"), version("B")] if p.startswith("texts/versions/") else shown)
    assert [k for k, _ in mt.online_findings(new_work())] == ([finding] if finding else [])


def test_expectations_keep_an_unmeasured_work_of_another_language(monkeypatch, tmp_path):
    from scripts import gaps
    work = new_work()
    work["hebrew"]["lang"] = "en"
    (tmp_path / "gaps.json").write_text(json.dumps({"works": {"Test Work": {"hebrew": {"expect": 7}}}}))
    (tmp_path / "last_export.txt").write_text("e")
    (tmp_path / "report.jsonl").write_text("")
    monkeypatch.setattr(gaps.sel, "CONFIG", tmp_path)
    monkeypatch.setattr(gaps, "CACHE", tmp_path)
    monkeypatch.setattr(gaps, "read_measure", lambda: [])
    monkeypatch.setattr(gaps, "works_resolved", lambda: [work])
    assert gaps.expectations(tmp_path / "report.jsonl")["works"] == {"Test Work": {"hebrew": {"expect": 7}}}
    (tmp_path / "gaps.json").write_text(json.dumps({"works": {}}))
    assert gaps.expectations(tmp_path / "report.jsonl")["works"] == {}          # reported as not measured
    # a corrected Hebrew work is measured by what the generator was given, not by merged
    del work["hebrew"]["lang"]
    (tmp_path / "main-text.json").write_text(json.dumps({"works": {"Test Work": {}}}))
    (tmp_path / "report.jsonl").write_text(json.dumps({"title": "Test Work", "given": {"hebrew": 5, "english": 0},
                                                       "written": {"hebrew": 4, "english": 0}}))
    assert gaps.expectations(tmp_path / "report.jsonl")["works"] == {
        "Test Work": {"hebrew": {"expect": 5, "documented": {"not-in-schema": 1}}}}


@pytest.mark.parametrize("name, machine", [
    ("AI Translation", True), ("AI-assisted translation", True), ("x, 2026 (Claude 3.7, ed. N)", True),
    ("['t', 'Gemini 3.5 pro']", True), ("Google Translate", True), ("ChatGPT", True),
    ("Tosefta Dem'ai", False), ("Dem’ai", False), ("Vilna, 1895", False), ("Jean-Claude Sudre", True)])
def test_machine_names(name, machine):
    # a person called Claude is flagged too: a finding is looked at and accepted, a miss is not seen
    assert bool(mt.MACHINE.search(name)) is machine


@pytest.mark.parametrize("ours, versions, finding, tied", [
    ("A", [version("A", priority=3), version("B")], "", False),
    ("A", [version("A"), version("B")], "", True),
    ("A", [version("A", priority=1), version("B", priority="2")], "lower priority", False),
    ("A", [version("A", primary=False), version("B")], "not primary", False),
    ("A", [version("A", primary=False)], "not primary", False),
    ("A", [version("B")], "gone", False),
    ("Vocalized Edition", [version("Sefaria Vocalized Edition")], "", False)])
def test_judge(ours, versions, finding, tied):
    kind, _, shared = mt.judge(ours, versions)
    assert (kind, shared) == (finding, tied)


def test_a_fragment_with_nearly_the_same_name_is_not_ours():
    kind, detail, _ = mt.judge("On Your Way ", [version("On Your Way", priority=1), version("On Your Way ")])
    assert (kind, detail) == ("lower priority", "On Your Way")


def test_check_limits_public_api_concurrency_by_default(monkeypatch):
    work = {"title": "Test Work", "hebrew": {"path": None, "versionTitle": "A", "source": "pinned"},
            "english": {"path": None}}
    files = {mt.sel.CONFIG / "works.resolved.json": {"works": [work]},
             fl.FILLS_PATH: {"works": {}, "files": {}}, mt.RULES: {}}
    monkeypatch.setattr(mt, "read", lambda p: files[p])
    monkeypatch.setattr(mt, "ask", lambda path: [version("A")])
    workers = []

    class ImmediatePool:
        def __init__(self, count):
            workers.append(count)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def map(self, fn, items):
            return map(fn, items)

    monkeypatch.setattr(mt, "ThreadPoolExecutor", ImmediatePool)
    assert mt.check() == 0
    assert workers == [3]


def test_check_reports_new_findings_and_accepts_the_listed(monkeypatch, tmp_path, capsys):
    def work(title, name):
        return {"title": title, "hebrew": {"path": None, "versionTitle": name, "source": "pinned"},
                "english": {"path": None}}
    files = {mt.sel.CONFIG / "works.resolved.json": {"works": [work("One", "A"), work("Two", "A")]},
             fl.FILLS_PATH: {"works": {}, "files": {}},
             mt.RULES: {"accepted": {"One": {"finding": "gone", "sefaria": "B", "why": "known"}}}}
    monkeypatch.setattr(mt, "read", lambda p: files[p])
    monkeypatch.setattr(mt, "ask", lambda path: [version("B")])
    assert mt.check(report=tmp_path / "r.json") == 1
    out = capsys.readouterr().out
    assert "gone: Two" in out and "gone: One" not in out and "findings: 1 accepted: 1" in out
    monkeypatch.setattr(mt, "ask", lambda path: [version("C")])       # another version than the accepted one
    assert mt.check() == 1 and "gone: One" in capsys.readouterr().out
    monkeypatch.setattr(mt, "ask", lambda path: None)
    assert mt.check() == 1 and "findings: 2 accepted: 0" in capsys.readouterr().out


def test_the_lists_in_the_repository_agree():
    rules = json.loads(mt.RULES.read_text("utf-8"))
    works = {w["title"]: w for w in json.loads((mt.sel.CONFIG / "works.resolved.json").read_text("utf-8"))["works"]}
    lines = dict(mt.sel.read_list("all"))
    for title, rule in rules["works"].items():
        main = works[title]["hebrew"]
        assert main["path"] == works[title]["prefix"] + rule["main"] and main.get("lang") == rule.get("lang")
        assert lines[title] == main["versionTitle"]
    assert set(rules["accepted"]) <= set(works)
    for w in works.values():
        assert not mt.MACHINE.search(w["hebrew"]["versionTitle"]), w["title"]
        if "/English/" in (w["hebrew"]["path"] or ""):
            assert w["hebrew"].get("lang") and not (w["hebrew"]["lang"] == "en" == w["english"].get("lang", "en")
                                                    and w["english"]["path"]), w["title"]


def test_a_fill_is_pinned_as_the_generator_reads_it(export):
    put, _ = export
    rel = PRE + "Hebrew/merged.json"
    old = mt.DEFAULT_DEST / rel
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"text": [["", "ישן"]], "versionTitle": "merged"}))
    put(rel, [["", "חדש"]])                                                     # a newer copy in the cache
    pin = mt.fill_pins([["אחד", ""]], [rel], merged=True)
    assert pin["sha256"] == hashlib.sha256((fl.cache_dir() / rel).read_bytes()).hexdigest()
