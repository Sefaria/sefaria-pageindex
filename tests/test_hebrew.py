"""Summary order (base texts first) and Hebrew summaries: language choice, gates, records. No model, no network."""
import json

import pytest

from jobs import gates, gates_he, runner, shards
from jobs.common import CONFIG, Scope
from tests.test_jobs import env, make_scope  # noqa: F401  (env is a fixture)
from tests.test_pack import GOOD, Engines, one_row_shards, real, select

HEB = "התקציר אומר שאלהים ברא."
SOURCE = ('אָמַר רַבִּי עֲקִיבָא: הַמּוֹצִיא מֵרְשׁוּת לִרְשׁוּת חַיָּיב. אָמַר אַבָּיֵי, תָּנֵינָא: שְׁבוּעוֹת שְׁתַּיִם. '
          'כמו שכתב הרמב"ם בפרק ג\' ושילם 40 זוז. זָכוֹר אֶת יוֹם הַשַּׁבָּת לְקַדְּשׁוֹ')


# ---------------------------------------------------------------- order
def test_order_every_priority_title_is_a_work():
    prio, n = runner.priority_bands()
    bands = json.loads((CONFIG / "summary-priority.json").read_text())["bands"]
    assert n == len(bands) == 4 and len(prio) == sum(len(b["titles"]) for b in bands)
    assert (prio["shabbat"], prio["genesis"], prio["rashi-on-shabbat"], prio["tur"]) == (0, 1, 2, 3)
    assert "rashi-on-genesis" in prio and "ramban-on-genesis" in prio and "ramban-on-job" not in prio


def test_order_a_misspelt_title_stops_the_run(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"bands": [{"name": "x", "titles": ["Shabbos"]}]}))
    with pytest.raises(SystemExit, match="Shabbos"):
        runner.priority_bands(p)


def test_order_base_texts_go_first_and_children_before_parents(env, monkeypatch):
    slugs = ["other", "tur", "rashi-on-shabbat", "genesis", "shabbat"]
    one_row_shards(env, monkeypatch, *slugs)
    monkeypatch.setattr(shards, "MAX_NODES", 1)                 # one row per call: the call order is the row order
    eng = Engines(monkeypatch, env)
    monkeypatch.setenv("JOBS_ENGINES", "agy")
    select(monkeypatch, *slugs)
    assert real() == 0
    got = [(rows[0]["work"], rows[0]["node"]) for _, rows in eng.calls]
    assert [w for w, _ in got[:3]] == ["shabbat"] * 3           # the parent opens and runs before the next band
    assert list(dict.fromkeys(w for w, _ in got)) == ["shabbat", "genesis", "rashi-on-shabbat", "tur", "other"]
    for slug in slugs:
        assert [n for w, n in got if w == slug] == ["T 1", "T 2", "T"]


# ---------------------------------------------------------------- Hebrew gates
@pytest.mark.parametrize("summary", [
    "רבי עקיבא מחייב את המוציא מרשות לרשות, ואביי מביא ראיה מהמשנה.",
    'הרמב"ם דן בחיוב ההוצאה "מרשות לרשות".',
    "הפסוק מצווה לזכור את יום השבת ולקדשו, ושילם 40 זוז.",
    "בפרק ג' נדון חיוב ההוצאה.",
    "מספר רב של שבועות נדון כאן, בן שלוש שנים.",
    "רב מתיר לשאת, ורבי אוסר."])                           # Rav and Rabbi followed by a verb, not by a name
def test_hebrew_faithful_summaries_pass(summary):
    assert gates_he.check_summary(summary, SOURCE) == []


@pytest.mark.parametrize("summary,why", [
    ("רבי טרפון פוטר את המוציא.", "name_not_in_text"),
    ("רבא מחייב את המוציא.", "name_not_in_text"),
    ('רש"י מחייב את המוציא.', "name_not_in_text"),
    ('אביי אומר "ההוצאה מותרת לכתחילה".', "quote_not_in_text"),
    ('אביי אומר "לרשות מרשות".', "quote_not_in_text"),
    ("בדף ז' נדון חיוב ההוצאה.", "ref_outside_node"),
    ('שבת צ"ו דנה בהוצאה.', "ref_outside_node"),
    ("המוציא משלם 200 זוז.", "number_not_in_text"),
    ("The passage discusses carrying.", "wrong_language"),
    ("אני לא יכול לסכם.", "meta_text"),
    ("מילה " * 51, "too_long")])
def test_hebrew_inventions_fail(summary, why):
    assert why in gates_he.check_summary(summary, SOURCE)


# ---------------------------------------------------------------- language of a run
def outputs_rows(env, slug="a"):
    return [r for p in sorted((env["shards"] / slug).glob("*.out.json")) for r in json.loads(p.read_text())["rows"]]


def test_lang_english_is_the_default_and_recorded(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a")
    eng = Engines(monkeypatch, env)
    monkeypatch.delenv("JOBS_SUMMARY_LANG", raising=False)
    select(monkeypatch, "a")
    assert real() == 0
    assert {r["lang"] for r in outputs_rows(env)} == {"en"}
    assert "in English" in runner.build_prompt({"rows": [dict(eng.calls[0][1][0], ref="T 1", children=[])]})


def test_lang_hebrew_is_asked_gated_and_recorded(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a")
    eng = Engines(monkeypatch, env, lambda engine, row: HEB)
    prompts = []
    monkeypatch.setattr(runner, "_run", lambda cmd, stdin, env=None, timeout=0: (
        prompts.append(cmd[-1] if cmd[0] == "agy" else stdin), eng.run(cmd, stdin, env, timeout))[1])
    monkeypatch.setenv("JOBS_SUMMARY_LANG", "he")
    select(monkeypatch, "a")
    assert real() == 0
    assert all("summaries, in Hebrew" in p for p in prompts)
    assert [(r["summary"], r["lang"]) for r in outputs_rows(env)] == [(HEB, "he")] * 3


def test_lang_switch_keeps_accepted_summaries_either_way(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a")
    sdir = env["shards"] / "a"
    (sdir / "1.out.json").write_text(json.dumps({"rows": [{"ref": "T 1", "summary": GOOD}]}))    # an older row
    (sdir / "2.out.json").write_text(json.dumps({"rows": [{"ref": "T 2", "summary": HEB, "lang": "he"}]}))
    eng = Engines(monkeypatch, env, lambda engine, row: HEB)
    monkeypatch.setenv("JOBS_SUMMARY_LANG", "he")
    select(monkeypatch, "a")
    assert real() == 0
    assert [[r["node"] for r in rows] for _, rows in eng.calls] == [["T"]]
    scope = Scope("a", env["scopes"])
    assert len(gates.accepted_state(scope, sdir)[0]) == 3
    monkeypatch.setenv("JOBS_SUMMARY_LANG", "en")
    assert real() == 0 and len(eng.calls) == 1


def test_lang_no_hebrew_text_stays_english_and_calls_are_not_mixed(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", "b")
    md = env["scopes"] / "b.md"
    lines = md.read_text(encoding="utf-8").split("\n")
    md.write_text("\n".join("English only words" if any("א" <= c <= "ת" for c in x) else x for x in lines),
                  encoding="utf-8")
    eng = Engines(monkeypatch, env, lambda engine, row: GOOD if row["work"] == "b" else HEB)
    monkeypatch.setenv("JOBS_SUMMARY_LANG", "he")
    select(monkeypatch, "a", "b")
    assert real() == 0
    assert all(len({r["work"] for r in rows}) == 1 for _, rows in eng.calls)
    assert {r["lang"] for r in outputs_rows(env, "a")} == {"he"}
    assert {r["lang"] for r in outputs_rows(env, "b")} == {"en"}


def test_lang_unknown_value_is_refused(env, monkeypatch):
    monkeypatch.setenv("JOBS_SUMMARY_LANG", "fr")
    with pytest.raises(SystemExit, match="JOBS_SUMMARY_LANG"):
        runner.run(["--scope", "a", "--engine", "fake"])
