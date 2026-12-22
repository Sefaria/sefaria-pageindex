"""Summary job: sharding, gates, judge, apply, driver (fake engine), ledger. No network, no model."""
import threading
import json
import os
import subprocess
from pathlib import Path

import pytest

from corpus import gen
from jobs import apply as japply
from jobs import common, gates, judge, runner, shards
from jobs.common import Scope, hebrew_words

REPO = Path(__file__).resolve().parent.parent
HE = "בְּרֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים"


def make_scope(root: Path, slug="t", chapters=3, verses=2, tok=500, notes=None, anchors=()):
    """Book `T` > chapters `T n` > verses `T n:m` (leaves); writes tree, sidecar and md."""
    root.mkdir(parents=True, exist_ok=True)
    md, side, line = [], [], 1
    tree_ch = []

    def add(ref, level, start, end, leaf, extra=None):
        r = {"ref": ref, "level": level, "line_start": start, "line_end": end, "tok_est": tok if not leaf else 40,
             "leaf": leaf}
        r.update(extra or {})
        side.append(r)

    book_start = 1
    md += ["# T", ""]
    line = 3
    for c in range(1, chapters + 1):
        cref = f"T {c}"
        cstart = line
        md += [f"## {cref}", ""]
        line += 2
        vnodes = []
        for v in range(1, verses + 1):
            vref = f"T {c}:{v}"
            vstart = line
            md += [f"### {vref}", "", HE, "", f"English of {vref}", ""]
            line += 6
            add(vref, 3, vstart, line - 1, True)
            node = {"title": vref, "node_id": f"{c}{v}", "line_num": vstart}
            if notes and vref in notes:
                node["note"] = notes[vref]
            vnodes.append(node)
        add(cref, 2, cstart, line - 1, False, {"anchor": True} if cref in anchors else None)
        ch = {"title": cref, "node_id": str(c), "line_num": cstart, "nodes": vnodes}
        if notes and cref in notes:
            ch["note"] = notes[cref]
        tree_ch.append(ch)
    add("T", 1, book_start, line - 1, False)
    (root / f"{slug}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (root / f"{slug}.sidecar.jsonl").write_text("\n".join(json.dumps(s) for s in reversed(side)) + "\n", encoding="utf-8")
    (root / f"{slug}.tree.json").write_text(json.dumps(
        {"doc_name": slug, "line_count": line, "structure": [{"title": "T", "node_id": "0", "line_num": 1,
                                                              "nodes": tree_ch}]}, indent=2, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def env(tmp_path, monkeypatch):
    sd = tmp_path / "scopes"
    shd = tmp_path / "shards"
    monkeypatch.setattr(common, "SCOPES_DIR", sd)
    monkeypatch.setenv("JOBS_SCOPES_DIR", str(sd))
    monkeypatch.setenv("JOBS_SHARDS_DIR", str(shd))
    monkeypatch.setenv("JOBS_LEDGER", str(tmp_path / "ledger.jsonl"))
    monkeypatch.setenv("JOBS_APPLY_LEDGER", str(tmp_path / "apply-ledger.jsonl"))
    monkeypatch.setenv("JOBS_ENGINE", "agy")
    monkeypatch.delenv("JOBS_FAKE_MODE", raising=False)
    monkeypatch.delenv("JOBS_FAKE_BAD_SHARDS", raising=False)
    return {"scopes": sd, "shards": shd, "ledger": tmp_path / "ledger.jsonl", "apply": tmp_path / "apply-ledger.jsonl",
            "tmp": tmp_path}


def write_outputs(env, slug="t", summary="A short faithful summary."):
    sdir = env["shards"] / slug
    scope = Scope(slug)
    for n in gates.shard_ids(sdir):
        inp = json.loads((sdir / f"{n}.in.json").read_text())
        (sdir / f"{n}.out.json").write_text(json.dumps(
            {"rows": [{"ref": r["ref"], "summary": summary} for r in inp["rows"]]}))
    return scope


# ---------------------------------------------------------------- sharding
def test_levels_and_unblocking(env):
    make_scope(env["scopes"])
    r = shards.make_scope("t")
    assert r["levels"] == [1] and r["wrote"] == 1
    inp = json.loads((env["shards"] / "t" / "1.in.json").read_text())
    assert [x["ref"] for x in inp["rows"]] == ["T 1", "T 2", "T 3"]
    assert inp["level"] == 1 and inp["rows"][0]["children"][0]["text"].startswith(HE)
    # the book is blocked until its chapters have accepted summaries
    assert shards.make_scope("t")["wrote"] == 0
    write_outputs(env)
    r = shards.make_scope("t")
    assert r["levels"] == [2] and r["wrote"] == 1
    book = json.loads((env["shards"] / "t" / "2.in.json").read_text())
    assert book["level"] == 2 and book["rows"][0]["ref"] == "T"
    assert [c.get("summary") for c in book["rows"][0]["children"]] == ["A short faithful summary."] * 3
    assert shards.make_scope("t")["wrote"] == 0      # re-run writes only what is missing


def test_node_cap(env, monkeypatch):
    make_scope(env["scopes"], chapters=5)
    monkeypatch.setattr(shards, "MAX_NODES", 2)
    shards.make_scope("t")
    sizes = [len(json.loads(p.read_text())["rows"]) for p in sorted((env["shards"] / "t").glob("*.in.json"))]
    assert sizes == [2, 2, 1]


def test_token_cap(env, monkeypatch):
    make_scope(env["scopes"], chapters=4)
    one = shards._size(shards._row(Scope("t"), "T 1", {}, set()))[0]
    monkeypatch.setattr(shards, "MAX_TOKENS", int(one * 2.5))
    shards.make_scope("t")
    sizes = [len(json.loads(p.read_text())["rows"]) for p in sorted((env["shards"] / "t").glob("*.in.json"))]
    assert sizes == [2, 2]


def test_skips_anchors_and_small_nodes(env):
    make_scope(env["scopes"], anchors={"T 2"})
    shards.make_scope("t")
    refs = [r["ref"] for r in json.loads((env["shards"] / "t" / "1.in.json").read_text())["rows"]]
    assert refs == ["T 1", "T 3"]
    make_scope(env["scopes"], slug="small", tok=399)
    assert shards.make_scope("small")["wrote"] == 0


def test_stale_notes_rewrite_only_that_shard(env, monkeypatch):
    make_scope(env["scopes"], chapters=4)
    monkeypatch.setattr(shards, "MAX_NODES", 2)
    shards.make_scope("t")
    write_outputs(env)
    sdir = env["shards"] / "t"
    make_scope(env["scopes"], chapters=4, notes={"T 1:1": "a catalogue note"})
    r = shards.make_scope("t")
    assert r["rewritten"] == 1
    assert not (sdir / "1.out.json").exists() and (sdir / "2.out.json").exists()
    assert json.loads((sdir / "1.in.json").read_text())["rows"][0]["notes"] == [{"ref": "T 1:1", "note": "a catalogue note"}]


def test_core_first_order(tmp_path, monkeypatch):
    cfg, sd = tmp_path / "config", tmp_path / "scopes"
    cfg.mkdir()
    sd.mkdir()
    (cfg / "works.core.txt").write_text("Beta\tv\nAlpha\tv\n")
    (cfg / "works.all.txt").write_text("Alpha\tv\nGamma\tv\nBeta\tv\n")
    (cfg / "works.mine.txt").write_text("Alpha\tv\nGamma\tv\nBeta\tv\n")
    monkeypatch.setattr(gen, "_slug_owner", None)
    for slug in ("alpha", "beta", "gamma"):
        (sd / f"{slug}.scopes.json").write_text(json.dumps({"scopes": [{"slug": slug}]}))
        (sd / f"{slug}.tree.json").write_text("{}")
    assert common.scope_slugs_for_list("mine", cfg, sd) == ["beta", "alpha", "gamma"]


# ---------------------------------------------------------------- gates
NODE_WORDS = hebrew_words(HE)


def test_hebrew_normalisation():
    assert hebrew_words("בְּרֵאשִׁ֖ית עַל־פְּנֵ֥י הַמָּֽיִם׃") == {"בראשית", "על", "פני", "המימ"}
    assert hebrew_words("מלך") == hebrew_words("מלך")
    assert hebrew_words("ך ם ן ף ץ") == {"כ", "מ", "נ", "פ", "צ"}


@pytest.mark.parametrize("summary,why", [
    ("God creates heaven and earth, per the word בראשית.", []),
    ("word " * 61, ["too_long"]),
    ("Uses the term שלום.", ["hebrew_not_in_text"]),
    ("See also Genesis 2:1 for more.", ["ref_outside_node"]),
    ("I cannot summarise this.", ["meta_text"]),
    ("As an AI, here it is.", ["meta_text"]),
    ("I'm unable to read it.", ["meta_text"]),
    ("", ["empty"]),
])
def test_summary_gates(summary, why):
    got = gates.check_summary(summary, "Genesis 1", NODE_WORDS)
    assert [g for g in got] == why or (why and set(why) <= set(got))


def test_ref_inside_rules():
    assert gates.check_summary("It covers Genesis 1:3 and Genesis 1:4-5.", "Genesis 1", set()) == []
    assert gates.check_summary("See Chapter 3.", "Genesis 1", set()) == []
    assert gates.check_summary("See Genesis 10.", "Genesis 1", set()) == ["ref_outside_node"]
    assert gates.check_summary("Mentions Genesis 3.", "Genesis", set()) == []


def _inp(n):
    return {"rows": [{"ref": f"T 1:{i}"} for i in range(1, n + 1)]}


def test_schema_and_ref_coverage(env):
    make_scope(env["scopes"], verses=3)
    scope = Scope("t")
    inp = {"rows": [{"ref": "T 1:1"}, {"ref": "T 1:2"}]}
    ok = {"rows": [{"ref": "T 1:1", "summary": "fine."}, {"ref": "T 1:2", "summary": "fine."}]}
    assert gates.check_shard(inp, ok, scope)["ok"]
    assert not gates.check_shard(inp, {"rows": "x"}, scope)["schema"]
    assert not gates.check_shard(inp, {"nope": 1}, scope)["ok"]
    missing = gates.check_shard(inp, {"rows": ok["rows"][:1]}, scope)
    assert missing["rows"]["T 1:2"] == ["missing"] and not missing["ok"]
    dup = gates.check_shard(inp, {"rows": ok["rows"] + [ok["rows"][0]]}, scope)
    assert dup["rows"]["T 1:1"] == ["duplicate"]
    extra = gates.check_shard(inp, {"rows": ok["rows"] + [{"ref": "Z", "summary": "x"}]}, scope)
    assert extra["rows"]["Z"] == ["unknown_ref"]


def test_five_percent_shard_rule(env):
    make_scope(env["scopes"], verses=40)
    scope = Scope("t")
    inp = _inp(40)
    rows = [{"ref": r["ref"], "summary": "fine."} for r in inp["rows"]]
    one = [dict(r) for r in rows]
    one[0]["summary"] = "I cannot do it."
    assert gates.check_shard(inp, {"rows": one}, scope)["ok"]          # 1/40 = 2.5%
    two = [dict(r) for r in one]
    two[1]["summary"] = "I cannot do it."
    assert gates.check_shard(inp, {"rows": two}, scope)["ok"]          # 2/40 = 5.0%: not more than 5%
    three = [dict(r) for r in two]
    three[2]["summary"] = "I cannot do it."
    res = gates.check_shard(inp, {"rows": three}, scope)
    assert not res["ok"] and res["failed"] == 3


# ---------------------------------------------------------------- judge
def test_sample_is_deterministic_and_nonempty():
    refs = [f"T {i}" for i in range(500)]
    a, b = judge.sample(refs), judge.sample(list(reversed(refs)))
    assert sorted(a) == sorted(b) and 1 <= len(a) < 30
    assert len(judge.sample(["T 1"])) == 1 and judge.sample([]) == []
    assert judge.parse_score('{"score": 2}') == 2 and judge.parse_score("nope") is None


def test_judge_caches_and_flags(env):
    make_scope(env["scopes"])
    shards.make_scope("t")
    write_outputs(env)
    calls = []

    def ask(prompt):
        calls.append(prompt)
        return '{"score": 0}'

    r1 = judge.judge_scope("t", ask=ask)
    assert r1["judged"] >= 1 and r1["failed"] == r1["judged"] and r1["flagged"]
    n = len(calls)
    assert (env["shards"] / "t" / "1.judge.json").exists()
    r2 = judge.judge_scope("t", ask=ask)
    assert len(calls) == n and r2["judged"] == r1["judged"]          # cached: never re-asked


# ---------------------------------------------------------------- apply
def test_apply_idempotent(env):
    make_scope(env["scopes"], notes={"T 1:1": "note"})
    shards.make_scope("t")
    write_outputs(env)
    shards.make_scope("t")
    write_outputs(env)
    sd = env["scopes"]
    assert japply.apply_scope("t", dry_run=True, scopes_dir=sd) == 4
    assert not env["apply"].exists()
    assert japply.apply_scope("t", scopes_dir=sd) == 4
    tree = json.loads((sd / "t.tree.json").read_text())
    book = tree["structure"][0]
    assert book["prefix_summary"] == book["summary"] == "A short faithful summary."
    assert book["nodes"][0]["nodes"][0]["note"] == "note"              # leaf keeps its note
    assert "summary" not in book["nodes"][0]["nodes"][0]
    assert "prefix_summary" not in book["nodes"][0]["nodes"][0]
    before = (sd / "t.tree.json").read_text()
    assert japply.apply_scope("t", dry_run=True, scopes_dir=sd) == 0
    assert japply.apply_scope("t", scopes_dir=sd) == 0
    assert (sd / "t.tree.json").read_text() == before
    rows = [json.loads(x) for x in env["apply"].read_text().splitlines()]
    assert [r["applied"] for r in rows] == [4, 0] and rows[0]["scope"] == "t"


def test_apply_dry_run_line(env, capsys):
    from spi.cli import main
    make_scope(env["scopes"])
    shards.make_scope("t")
    write_outputs(env)
    assert main(["apply", "--scope", "t", "--dry-run"]) == 0
    assert capsys.readouterr().out.strip() == "trees: 1 to apply: 3"


# ---------------------------------------------------------------- driver (fake engine)
def run_fake(argv, capsys):
    code = runner.run(argv)
    out = capsys.readouterr()
    return code, out.out.strip().splitlines(), out.err


def test_fake_run_resume_and_ledger(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=4)
    monkeypatch.setattr(shards, "MAX_NODES", 2)
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == 0 and lines[-1] == "ran: 3 skipped: 0"          # 2 chapter shards + the book shard
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert lines[-1] == "ran: 0 skipped: 3"
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    assert len(rows) == 3
    assert set(rows[0]) == {"scope", "shard", "engine", "model", "attempt", "status", "seconds", "at",
                            "shards", "rows", "rows_ok", "members"}
    assert {(r["status"], r["attempt"]) for r in rows} == {("ok", 1)}
    assert [r["engine"] for r in rows] == ["agy", "cursor", "agy"]          # the pool rotates the engines


def test_fake_default_dirs_are_separate(tmp_path, monkeypatch):
    monkeypatch.delenv("JOBS_SHARDS_DIR", raising=False)
    monkeypatch.delenv("JOBS_LEDGER", raising=False)
    monkeypatch.setenv("JOBS_ENGINE", "fake")
    assert common.shards_root().name == "shards-fake" and common.ledger_path().name == "ledger.fake.jsonl"
    monkeypatch.setenv("JOBS_ENGINE", "agy")
    assert common.shards_root().name == "shards" and common.ledger_path().name == "ledger.jsonl"


def test_limit_offset_and_fresh_scope(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=4)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake", "--limit", "2", "--offset", "1"], capsys)
    sdir = env["shards"] / "t"
    assert lines[-1] == "ran: 2 skipped: 0"
    assert sorted(p.name for p in sdir.glob("*.out.json")) == ["2.out.json", "3.out.json"]
    marker = json.loads((sdir / "3.out.json").read_text())
    (sdir / "3.out.json").write_text(json.dumps({"rows": marker["rows"], "marker": 1}))
    inputs = {p.name: p.read_text() for p in sdir.glob("*.in.json")}
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake", "--limit", "1", "--offset", "1", "--fresh"], capsys)
    assert lines[-1] == "ran: 1 skipped: 0"
    assert "marker" in json.loads((sdir / "3.out.json").read_text())      # not selected: untouched
    assert {p.name: p.read_text() for p in sdir.glob("*.in.json") if p.name in inputs} == inputs


def test_quota_never_ends_the_run(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=3)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setattr(runner, "_FAKE_QUOTA_SEEN", set())
    monkeypatch.setenv("JOBS_FAKE_MODE", "quota")
    monkeypatch.setenv("JOBS_FAKE_QUOTA_ONCE", "1")
    monkeypatch.setenv("JOBS_QUOTA_MARGIN_S", "0")
    monkeypatch.setenv("JOBS_QUOTA_POLL_S", "0.05")
    monkeypatch.setenv("JOBS_MAX_QUOTA_WAIT_S", "0")          # the old stop rule no longer applies
    code, lines, err = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == 0 and any("waiting" in ln for ln in lines)


def test_quota_parks_one_engine_and_the_other_finishes(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=3)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setenv("JOBS_FAKE_MODE", "quota")
    monkeypatch.setenv("JOBS_FAKE_QUOTA_ENGINES", "agy")
    code, lines, err = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == 0
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    assert [r["engine"] for r in rows if r["status"] == "ok"] and all(
        r["engine"] == "cursor" for r in rows if r["status"] == "ok")
    assert not any(r["engine"] == "sonnet" for r in rows)            # a quota never moves work to Sonnet


def test_quota_waits_for_reset_then_resumes(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=2)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setattr(runner, "_FAKE_QUOTA_SEEN", set())
    monkeypatch.setenv("JOBS_FAKE_MODE", "quota")
    monkeypatch.setenv("JOBS_FAKE_QUOTA_ONCE", "1")               # each engine is out once, for "0m1s"
    monkeypatch.setenv("JOBS_QUOTA_MARGIN_S", "0")
    monkeypatch.setenv("JOBS_QUOTA_POLL_S", "0.05")
    code, lines, err = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == 0 and len(list((env["shards"] / "t").glob("*.out.json"))) >= 2
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    assert sum(r["status"] == "quota" for r in rows) == 2 and not any(r["engine"] == "sonnet" for r in rows)


def test_reset_seconds_and_pool_engines(monkeypatch):
    monkeypatch.setenv("JOBS_QUOTA_MARGIN_S", "0")
    assert runner.reset_seconds("Individual quota reached. Resets in 52m39s.") == 52 * 60 + 39
    assert runner.reset_seconds("Resets in 1h 5m") == 3900
    assert runner.reset_seconds("rate limit") == 3600
    monkeypatch.delenv("JOBS_ENGINES", raising=False)
    assert runner.pool_engines("cursor") == ["cursor", "agy"]
    monkeypatch.setenv("JOBS_ENGINES", "agy,cursor,haiku")
    assert runner.pool_engines(None) == ["agy", "cursor", "haiku"]
    monkeypatch.setenv("JOBS_ENGINES", "gpt")
    with pytest.raises(SystemExit):
        runner.pool_engines(None)


def test_pool_retries_on_tried_engine_when_the_other_is_parked_for_days(env):
    """A plain gate failure may return to a tried engine when the others are out for days; a refusal never does."""
    job = runner.Run([], ["agy", "cursor"], {}, True, 1)
    job.pool.block("agy", 135 * 3600)
    it = runner.Item("t", 1, "T 1", 0, (0, 1, 0), {"tried": ["cursor"]})
    assert job.eligible(it, "cursor")
    it.strict = True
    assert not job.eligible(it, "cursor")
    assert job.pool.free() == ["cursor"] and job.pool.next_reset() > 134 * 3600


def test_other_engine_retry(env, capsys, monkeypatch):
    make_scope(env["scopes"])
    monkeypatch.setenv("JOBS_FAKE_MODE", "other_ok")
    monkeypatch.setenv("JOBS_FAKE_BAD_SHARDS", "1")
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines() if json.loads(x)["shard"] == 1]
    assert code == 0
    assert [(r["engine"], r["attempt"], r["status"]) for r in rows] == [("agy", 1, "gate_fail"), ("cursor", 2, "ok")]


def test_fallback_ceiling_leaves_shards_failed_and_keeps_going(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=3)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setenv("JOBS_FAKE_MODE", "fallback")
    monkeypatch.setenv("JOBS_FALLBACK_FLOOR", "0")
    code, lines, err = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == runner.EXIT_FAILED_ROWS and "still failing" in err  # no pause: every shard was tried
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    assert not any(r["engine"] == "sonnet" for r in rows)              # nothing over the ceiling reached Sonnet
    assert {m[1] for r in rows for m in r["members"]} == {
        int(p.name.split(".")[0]) for p in (env["shards"] / "t").glob("*.in.json")}
    assert any("not sent to Sonnet" in ln for ln in lines)


def test_fallback_floor_allows_early_fallbacks_then_skips(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=6)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setenv("JOBS_FAKE_MODE", "fallback")
    monkeypatch.setenv("JOBS_FALLBACK_FLOOR", "2")
    code, lines, err = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == runner.EXIT_FAILED_ROWS
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    assert sum(r["engine"] == "sonnet" for r in rows) == 2             # the floor, then the rest are left failed


def test_fallback_ceiling_counts_the_ledger_across_resumes(env, monkeypatch):
    rows = [{"scope": "x", "shard": i, "engine": "agy", "attempt": 1, "status": "ok"} for i in range(300)]
    rows += [{"scope": "x", "shard": i, "engine": "sonnet", "attempt": 3, "status": "ok"} for i in range(6)]
    env["ledger"].write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setenv("JOBS_FALLBACK_FLOOR", "0")
    st = runner.RunState()
    assert (st.prior_attempted, st.prior_fallbacks) == (300, 6)
    assert not runner.fallback_allowed(st)                            # 7 > 2% of 300
    st.attempted = 100
    assert runner.fallback_allowed(st)                                # 7 <= 2% of 400


def test_stopped_run_dispatches_nothing(env, monkeypatch):
    job = runner.Run([], ["agy"], {}, True, 1)
    job.state.stop.set()
    monkeypatch.setattr(job, "next_call", lambda: (_ for _ in ()).throw(AssertionError("dispatched")))
    job.loop()
    assert job.state.attempted == 0


def test_fallback_under_ceiling_uses_sonnet(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=60)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setenv("JOBS_FAKE_MODE", "fallback")
    monkeypatch.setenv("JOBS_FAKE_BAD_SHARDS", "60")
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == 0
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    order = [r["engine"] for r in rows if r["shard"] == 60][:3]
    assert set(order[:2]) == {"agy", "cursor"} and order[2] == "sonnet"   # two different engines, then Sonnet
    assert sum(r["engine"] == "sonnet" for r in rows) == 1


def test_gate_report_and_json(env, capsys, monkeypatch):
    from spi.cli import main
    make_scope(env["scopes"], chapters=4)
    monkeypatch.setattr(shards, "MAX_NODES", 2)
    shards.make_scope("t")
    sdir = env["shards"] / "t"
    write_outputs(env)
    (sdir / "2.out.json").unlink()
    from spi.commands import jobs as jobs_cmd
    monkeypatch.setattr(jobs_cmd, "judge_call", lambda prompt: (0, json.dumps({"result": '{"score": 2}'}), ""))
    assert main(["gate", "--scope", "t", "--report"]) == 0
    assert capsys.readouterr().out.strip().splitlines() == ["shards passed: 1 failed: 0", "shards missing: 1 failed: 0"]
    runner_rows = [{"scope": "t", "shard": 1, "engine": "agy", "attempt": 1}, {"scope": "t", "shard": 2, "engine": "agy", "attempt": 1},
                   {"scope": "t", "shard": 2, "engine": "sonnet", "attempt": 3}]
    env["ledger"].write_text("\n".join(json.dumps(r) for r in runner_rows) + "\n")
    assert main(["gate", "--scope", "t", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["passed"] == 1 and d["missing"] == 1 and d["failed"] == 0
    assert d["judge_fail_rate"] == 0.0 and d["sonnet_fallback_rate"] == 0.5


# ---------------------------------------------------------------- engines and run.sh
def test_run_sh_no_forbidden_flags():
    text = (REPO / "jobs" / "run.sh").read_text()
    for word in ("dangerously", "skip-permissions", "--force", "--yolo", "--trust"):
        assert word not in text
    for word in ("dangerously", "skip-permissions", "--force", "--yolo", "--trust"):
        assert word not in (REPO / "jobs" / "runner.py").read_text()


def test_run_sh_fake_end_to_end(env):
    make_scope(env["scopes"])
    e = dict(os.environ, JOBS_ENGINE="fake")
    out = subprocess.run(["bash", str(REPO / "jobs" / "run.sh"), "--scope", "t"], cwd=REPO, env=e,
                         capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.strip().splitlines()[-1] == "ran: 2 skipped: 0"
    out = subprocess.run(["bash", str(REPO / "jobs" / "run.sh"), "--scope", "t"], cwd=REPO, env=e,
                         capture_output=True, text=True)
    assert out.stdout.strip().splitlines()[-1] == "ran: 0 skipped: 2"


def test_engine_model_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("JOBS_CURSOR_MODEL", raising=False)
    with pytest.raises(SystemExit):
        runner.engine_model("cursor")
    monkeypatch.setenv("JOBS_CURSOR_MODEL", "model-low-fast")
    with pytest.raises(SystemExit):
        runner.engine_model("cursor")
    monkeypatch.setenv("JOBS_CURSOR_MODEL", "model-low")
    assert runner.engine_model("cursor") == "model-low"


def real_run(env, monkeypatch, fake_run):
    """A non-fake run with every engine subprocess replaced."""
    make_scope(env["scopes"], chapters=3)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    monkeypatch.setattr(runner, "WORK_DIR", env["tmp"] / "work")
    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setenv("JOBS_AGY_MODEL", os.environ.get("JOBS_AGY_MODEL") or "picked-model")
    monkeypatch.setenv("JOBS_CURSOR_MODEL", "picked-model")
    monkeypatch.setenv("JOBS_MAX_CPU_C", "0")
    monkeypatch.delenv("JOBS_ENGINES", raising=False)
    return runner.run(["--scope", "t", "--engine", "agy"])


@pytest.mark.parametrize("override,expected", [("my-agy-model", "my-agy-model"), ("", "picked-model")])
def test_agy_model_override(env, monkeypatch, override, expected):
    seen = []

    def fake_run(cmd, stdin, env=None, timeout=0):
        seen.append(cmd)
        return 1, "", "error: invalid model selection", 0.1

    monkeypatch.setenv("JOBS_AGY_MODEL", override)
    real_run(env, monkeypatch, fake_run)
    assert seen[0][:3] == ["agy", "--model", expected]


def test_agy_model_override_refuses_fast(monkeypatch):
    monkeypatch.setenv("JOBS_AGY_MODEL", "gemini-4-fast")
    with pytest.raises(SystemExit):
        runner.engine_model("agy")


def test_invalid_model_stops_without_sonnet(env, capsys, monkeypatch):
    seen = []
    msg = ('error: invalid model selection (--model "gemini-4-argon-low" --effort ""): '
           'model gemini-4-argon-low is not recognized')

    def fake_run(cmd, stdin, env=None, timeout=0):
        seen.append(cmd[0])
        return 1, "", msg, 0.1

    monkeypatch.delenv("JOBS_AGY_MODEL", raising=False)
    code = real_run(env, monkeypatch, fake_run)
    assert code == runner.EXIT_CONFIG and code not in (0, 1, runner.EXIT_FAILED_ROWS, runner.EXIT_LOCKED)
    assert "invalid model configuration" in capsys.readouterr().err
    assert seen == ["agy"]                  # no retry, no other shard, and Sonnet (claude) is never called
    rows = [json.loads(x) for x in env["ledger"].read_text().splitlines()]
    assert [(r["engine"], r["status"]) for r in rows] == [("agy", "engine_error")]


def test_invalid_model_text_in_a_successful_reply_is_not_a_config_error(monkeypatch):
    reply = json.dumps({"result": "invalid model selection"})
    monkeypatch.setattr(runner, "_run", lambda *a, **k: (0, reply, "", 0.1))
    assert runner.call_real("agy", "m", "p")[0] == "bad_json"


def test_engine_command_lines(monkeypatch):
    seen = []

    def fake_run(cmd, stdin, env=None, timeout=0):
        seen.append((cmd, stdin))
        return 0, json.dumps({"structured_output": {"rows": []}}), "", 0.1

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.delenv("JOBS_CURSOR_ARGS", raising=False)
    assert runner.call_real("agy", "m1", "PROMPT")[0] == "ok"
    assert seen[-1][0][:5] == ["agy", "--model", "m1", "--output-format", "json"] and seen[-1][0][-1] == "-p=PROMPT"
    runner.call_real("cursor", "m2", "PROMPT")
    assert seen[-1][0][:3] == ["cursor-agent", "-p", "--output-format"] and seen[-1][1] == "PROMPT"
    assert "PROMPT" not in seen[-1][0]      # on stdin, never argv (E2BIG over 128 KB)
    monkeypatch.setenv("JOBS_CURSOR_ARGS", "--extra a")
    runner.call_real("cursor", "m2", "PROMPT")
    assert "--extra" in seen[-1][0]
    runner.call_real("sonnet", "ignored", "PROMPT")
    assert seen[-1][0][:3] == ["claude", "-p", "--model"] and "claude-sonnet-5-5" in seen[-1][0] and seen[-1][1] == "PROMPT"


def test_parse_engine_output_and_quota(monkeypatch):
    assert runner.parse_engine_output(json.dumps({"structured_output": {"rows": [1]}}))[0] == {"rows": [1]}
    assert runner.parse_engine_output(json.dumps({"result": "```json\n{\"rows\": []}\n```"}))[0] == {"rows": []}
    assert runner.parse_engine_output("garbage")[0] is None
    monkeypatch.setattr(runner, "_run", lambda *a, **k: (1, "", "Error: 429 rate limit exceeded", 0.1))
    assert runner.call_real("agy", "m", "p")[0] == "quota"
    monkeypatch.setattr(runner, "_run", lambda *a, **k: (1, "", "segfault", 0.1))
    assert runner.call_real("agy", "m", "p")[0] == "engine_error"


def test_chapter_note_is_context_not_summary(env, monkeypatch):
    make_scope(env["scopes"], chapters=2, notes={"T 1": "chapter note", "T 1:2": "verse note"})
    shards.make_scope("t")
    rows = {r["ref"]: r for p in sorted((env["shards"] / "t").glob("*.in.json")) for r in json.loads(p.read_text())["rows"]}
    assert rows["T 1"]["notes"] == [{"ref": "T 1", "note": "chapter note"}, {"ref": "T 1:2", "note": "verse note"}]
    assert rows["T 2"]["notes"] == []


# ---------------------------------------------------------------- host cool-down gate
def test_wait_until_cool_holds_while_hot(monkeypatch):
    import threading as th
    temps = iter([99.0, 90.0, 70.0])
    monkeypatch.setattr(runner, "_cpu_temp_c", lambda: next(temps))
    monkeypatch.setattr(runner, "_mem_available_gb", lambda: 8.0)
    monkeypatch.setenv("JOBS_MAX_CPU_C", "85")
    monkeypatch.setenv("JOBS_COOL_POLL_S", "0")
    runner.wait_until_cool(th.Event(), "t/1")
    with pytest.raises(StopIteration):
        next(temps)                                   # it read all three: waited through 99 and 90


def test_wait_until_cool_low_memory_and_off(monkeypatch):
    import threading as th
    mems = iter([0.5, 3.0])
    monkeypatch.setattr(runner, "_cpu_temp_c", lambda: 50.0)
    monkeypatch.setattr(runner, "_mem_available_gb", lambda: next(mems))
    monkeypatch.setenv("JOBS_COOL_POLL_S", "0")
    runner.wait_until_cool(th.Event(), "t/1")
    monkeypatch.setenv("JOBS_MAX_CPU_C", "0")
    monkeypatch.setattr(runner, "_cpu_temp_c", lambda: 120.0)
    runner.wait_until_cool(th.Event(), "t/1")         # off: returns at once


def test_scope_cache_is_bounded(monkeypatch):
    made = []
    monkeypatch.setattr(runner, "Scope", lambda slug, d: made.append(slug) or slug)
    monkeypatch.setattr(runner, "SCOPE_CACHE", 2)
    st = runner.RunState()
    for slug in ["a", "b", "a", "c", "a", "b"]:
        st.scope(slug)
    assert list(st.scopes) == ["a", "b"] and made == ["a", "b", "c", "b"]
