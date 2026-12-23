"""The answer grader (eval/grade.py), on a made-up book. No data folder is needed."""
import json

import pytest

from eval import grade

BOOK = """# Made Book

## Made Book 2

### Made Book 2:1

The quick fox jumps over the lazy dog near water.

### Made Book 2:2

אמר רַבִּי הדגים שוחים בים הגדול מאד.

### Made Book 2:3

Nothing but the third passage of this little book.

## Made Book 48

### Made Book 48:2

A passage in the forty eighth chapter of the book.
"""


def question(points, fail=(), bars=None):
    return {"id": "q", "kind": "test", "question": "?",
            "scopes": [{"title": "Made Book", "file": "made", "he": ["ספר בדוי"]}],
            "points": points, "fail": list(fail), "bars": bars or {}}


def refs_point(*of, least=1, human=False, pid="p"):
    return {"id": pid, "statement": "s", "any_refs": [{"min": least, "of": list(of)}], "human": human}


@pytest.fixture
def data(tmp_path):
    (tmp_path / "scopes").mkdir()
    (tmp_path / "scopes" / "made.md").write_text(BOOK, encoding="utf-8")
    return tmp_path


def status(data, point, answer, **kwargs):
    return grade.grade(question([point]), answer, data, **kwargs)["points"][0]["status"]


@pytest.mark.parametrize("answer", [
    "See Made Book 2:1.",
    "See Made Book 2:1-3.",
    "[here](https://www.sefaria.org/Made_Book.2.1)",
    "כך כתוב (ספר בדוי ב׳:א׳).",
    'Text\n```citations\n[{"ref": "Made Book 2:1", "quote": "fox"}]\n```',
    'It says "the quick fox jumps over the lazy dog" there.',
    'It says "the quick fox jumps ... lazy dog near water" there.',
])
def test_reached(data, answer):
    assert status(data, refs_point("Made Book 2:1"), answer) == "pass"


@pytest.mark.parametrize("answer", [
    "See Made Book 2 and ספר בדוי ב׳.",              # a chapter does not prove a passage
    "See Made Book 2:10.",
    "See Other Made Book 12:1.",
    "The quick fox jumps over the lazy dog near water.",  # not quoted
    'It says "the quick fox sleeps under the lazy dog" there.',
])
def test_not_reached(data, answer):
    assert status(data, refs_point("Made Book 2:1"), answer) == "fail"


def test_hebrew_quote_with_vowels_in_the_book(data):
    assert status(data, refs_point("Made Book 2:2"), 'כתוב "הדגים שוחים בים הגדול" שם.') == "pass"


def test_hebrew_ref_of_two_letters(data):
    assert status(data, refs_point("Made Book 48:2"), "(ספר בדוי מ״ח:ב׳)") == "pass"


def test_a_section_is_reached_by_a_passage_inside_it(data):
    assert status(data, refs_point("Made Book 2"), "Made Book 2:3") == "pass"


def test_minimum_count_and_grouped_refs_count_once(data):
    point = refs_point(["Made Book 2:1", "Made Book 2:2"], "Made Book 2:3", least=2)
    assert status(data, point, "Made Book 2:1 and Made Book 2:2") == "fail"
    assert status(data, point, "Made Book 2:2 and Made Book 2:3") == "pass"


def test_words(data):
    point = {"id": "p", "statement": "s", "words": [["lazy dog", "sleepy dog"], ["water"]], "human": False}
    assert status(data, point, "a sleepy dog by the water") == "pass"
    assert status(data, point, "a sleepy dog") == "fail"


def test_human_point(data):
    point = refs_point("Made Book 2:1", human=True)
    assert status(data, point, "Made Book 2:1") == "needs a human"
    assert status(data, point, "Made Book 2:1", marks={"p": "pass"}) == "pass"
    assert status(data, point, "Made Book 2:1", marks={"p": "fail"}) == "fail"
    assert status(data, point, "nothing", marks={"p": "pass"}) == "fail"   # a mark cannot overrule the code


def test_no_pass_while_a_mark_is_missing(data):
    q = question([refs_point("Made Book 2:1")], fail=[{"id": "f", "statement": "s", "hints": ["only hints"]}])
    result = grade.grade(q, "Made Book 2:1. These are only hints.", data)
    assert result["verdict"] == "needs a human"
    assert result["fail_conditions"][0]["seen"] == ["These are only hints."]
    assert grade.grade(q, "Made Book 2:1", data, marks={"f": "pass"})["verdict"] == "pass"
    assert grade.grade(q, "Made Book 2:1", data, marks={"f": "fail"})["verdict"] == "fail"


def test_removed_quote_placeholder_fails(data):
    q = question([refs_point("Made Book 2:1")])
    result = grade.grade(q, 'Made Book 2:1 "[quote removed: not found in the source]"', data)
    assert result["verdict"] == "fail"


def test_bars(data):
    q = question([refs_point("Made Book 2:1")], bars={"cost_usd": 1.0, "seconds": 60, "dropped_quotes": 1})
    ok = grade.grade(q, "Made Book 2:1", data, facts={"cost_usd": 1.0, "seconds": 60, "dropped_quotes": 1})
    assert ok["verdict"] == "pass"
    over = grade.grade(q, "Made Book 2:1", data, facts={"cost_usd": 1.01})
    assert over["verdict"] == "fail"
    assert [b["status"] for b in over["bars"]] == ["fail", "not checked", "not checked"]


def test_a_ref_that_is_not_in_the_book_is_an_error(data):
    with pytest.raises(ValueError, match="Made Book 9:9"):
        grade.grade(question([refs_point("Made Book 9:9")]), "x", data)


def test_unknown_mark_is_an_error(data):
    with pytest.raises(ValueError, match="nope"):
        grade.grade(question([refs_point("Made Book 2:1")]), "x", data, marks={"nope": "pass"})


def test_cli(data, tmp_path, capsys):
    questions = tmp_path / "q.jsonl"
    questions.write_text(json.dumps(question([refs_point("Made Book 2:1", human=True)])) + "\n")
    answer = tmp_path / "a.md"
    answer.write_text("Made Book 2:1")
    marks = tmp_path / "m.json"
    marks.write_text(json.dumps({"question": "q", "marks": {"p": "pass"}}))
    args = [str(answer), "--question", "q", "--questions", str(questions), "--data", str(data)]
    assert grade.main(args) == 2
    assert grade.main(args + ["--marks", str(marks)]) == 0
    assert '"verdict": "pass"' in capsys.readouterr().out
    marks.write_text(json.dumps({"question": "other", "marks": {}}))
    with pytest.raises(ValueError, match="other"):
        grade.main(args + ["--marks", str(marks)])


def test_the_question_file_is_well_formed():
    questions = grade.load_questions(grade.QUESTIONS)
    assert len(questions) == 7
    for q in questions.values():
        ids = [p["id"] for p in q["points"] + q["fail"]]
        assert len(ids) == len(set(ids))
        assert q["id"] == "sefer-hakanah" or q["reviewed"] is False
        for p in q["points"]:
            assert p["human"] or p.get("any_refs") or p.get("words"), p["id"]


MODELS = {"lead": "lead-1", "librarian": "lib-1", "reader": "read-1"}


def result(data, answer, models=MODELS, run=1, **more):
    q = question([refs_point("Made Book 2:1")], bars={"cost_usd": 1.0})
    return grade.grade(q, answer, data, facts={"models": models, "run": run, "cost_usd": 0.5, **more})


def test_a_result_records_how_it_was_run(data):
    out = result(data, "Made Book 2:1", run=3, service_commit="abc", plugin_ref="v1")
    assert out["run"] == {"models": MODELS, "service_commit": "abc", "plugin_ref": "v1", "run": 3}


def test_models_are_all_three_or_none(data):
    with pytest.raises(ValueError, match="lead, librarian and reader"):
        result(data, "x", models={"lead": "lead-1"})


def test_compare_has_a_row_per_point_and_counts_runs(data):
    a = [result(data, "Made Book 2:1", run=1), result(data, "nothing", run=2)]
    b = [result(data, "Made Book 2:1", run=1, service_commit="def")]
    out = grade.compare({"before": a, "after": b})
    assert "cases: 1" in out
    assert "runs per case: before 2, after 1" in out
    assert "def" in out and "lead-1" in out
    row = next(line for line in out.splitlines() if line.startswith("| q | p |"))
    assert row == "| q | p | pass 1, fail 1 | pass 1 |"
    assert "| q | cost_usd | pass 2 | pass 1 |" in out


@pytest.mark.parametrize("models, message", [
    ({**MODELS, "reader": "read-2"}, "different model sets"),
    (None, "no models recorded"),
])
def test_compare_refuses(data, tmp_path, capsys, models, message):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(result(data, "x")))
    b.write_text(json.dumps([result(data, "x", models=models)]))
    assert grade.main(["--compare", str(a), str(b)]) == 3
    assert message in capsys.readouterr().err


def test_compare_from_the_command_line(data, tmp_path, capsys):
    answer = tmp_path / "a.md"
    answer.write_text("Made Book 2:1")
    questions = tmp_path / "q.jsonl"
    questions.write_text(json.dumps(question([refs_point("Made Book 2:1")])) + "\n")
    out = tmp_path / "r.json"
    assert grade.main([str(answer), "--question", "q", "--questions", str(questions), "--data", str(data),
                       "--model-lead", "l", "--model-librarian", "b", "--model-reader", "r",
                       "--run", "1", "--json", str(out)]) == 0
    capsys.readouterr()
    assert grade.main(["--compare", str(out), str(out)]) == 0
    assert "| q | p | pass 1 | pass 1 |" in capsys.readouterr().out
