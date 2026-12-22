"""Packed calls, row-level acceptance, order, quota waits, rolling apply. No model, no network."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from jobs import apply as japply
from jobs import gates, runner, shards
from jobs.common import Scope
from spi.cli import main as spi_main
from tests.test_jobs import env, make_scope, run_fake  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parent.parent
GOOD = "A short faithful summary."
BAD = "I cannot summarise this."


def ledger(env):
    return [json.loads(x) for x in env["ledger"].read_text().splitlines()]


def outputs(env, slug):
    out = {}
    for p in sorted((env["shards"] / slug).glob("*.out.json")):
        out[p.name] = {r["ref"]: r["summary"] for r in json.loads(p.read_text())["rows"]}
    return out


def one_row_shards(env, monkeypatch, *slugs, chapters=2):
    """Scopes whose shards hold one row each, as they lie on disk before a run packs them."""
    with monkeypatch.context() as m:
        m.setattr(shards, "MAX_NODES", 1)
        for slug in slugs:
            make_scope(env["scopes"], slug=slug, chapters=chapters)
            shards.make_scope(slug)


class Engines:
    """Replaces every engine subprocess; `answer(engine, row)` gives a row's summary (None drops the row)."""

    def __init__(self, monkeypatch, env, answer=lambda engine, row: GOOD):
        self.calls = []
        self.answer = answer
        monkeypatch.setattr(runner, "WORK_DIR", env["tmp"] / "work")
        monkeypatch.setenv("JOBS_CURSOR_MODEL", "picked-model")
        monkeypatch.setenv("JOBS_AGY_MODEL", "picked-model")
        monkeypatch.setattr(runner, "_run", self.run)
        monkeypatch.setenv("JOBS_MAX_CPU_C", "0")
        monkeypatch.setenv("JOBS_CLAUDE_ENV", str(env["tmp"] / "none.env"))
        monkeypatch.delenv("JOBS_ENGINES", raising=False)
        monkeypatch.delenv("JOBS_STATUS", raising=False)

    def run(self, cmd, stdin, env=None, timeout=0):
        engine = {"agy": "agy", "cursor-agent": "cursor"}.get(cmd[0])
        if engine is None:
            engine = "sonnet" if runner.SONNET_MODEL in cmd else "haiku"
        prompt = cmd[-1][3:] if engine == "agy" else stdin
        rows = json.loads(prompt[prompt.index("INPUT:\n") + 7:])["rows"]
        self.calls.append((engine, rows))
        got = [(r["ref"], self.answer(engine, r)) for r in rows]
        return 0, json.dumps({"structured_output": {"rows": [{"ref": i, "summary": s} for i, s in got if s is not None]}}), "", 0.1


def real(*argv):
    return runner.run(list(argv) or ["--scope", "a", "--engine", "agy"])


def select(monkeypatch, *slugs):
    monkeypatch.setattr(runner, "selection", lambda args: list(slugs))


# ---------------------------------------------------------------- packing
def test_split_one_call_over_shards_and_scopes(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", "b")
    eng = Engines(monkeypatch, env)
    select(monkeypatch, "a", "b")
    assert real() == 0
    engine, rows = eng.calls[0]
    ids = [r["ref"] for r in rows]                                           # short ids, never the real ref
    assert ids == runner.call_ids([(r["work"], r["node"]) for r in rows])
    assert [(r["work"], r["node"]) for r in rows] == [("a", "T 1"), ("a", "T 2"), ("b", "T 1"), ("b", "T 2")]
    for slug in ("a", "b"):
        out = outputs(env, slug)
        assert out["1.out.json"] == {"T 1": GOOD} and out["2.out.json"] == {"T 2": GOOD}
        assert out["3.out.json"] == {"T": GOOD}                              # the level above opened and ran
    first = ledger(env)[0]
    assert (first["shards"], first["rows"], first["rows_ok"], first["status"]) == (4, 4, 4, "ok")
    assert first["members"] == [["a", 1, 1], ["a", 2, 1], ["b", 1, 1], ["b", 2, 1]]
    assert runner.prior_ledger_counts() == (6, 0)                            # distinct shards, not calls


@pytest.mark.parametrize("mangle,why", [(lambda ids: ["1", "2", "3", "4"], "unknown_id"),
                                        (lambda ids: ids + ["999"], "unknown_id"),
                                        (lambda ids: ids + ids[:1], "duplicate_id")],
                         ids=["renumbered", "one_extra", "repeated"])
def test_split_reply_with_a_wrong_id_is_rejected_whole(env, monkeypatch, mangle, why):
    one_row_shards(env, monkeypatch, "a", "b")
    eng = Engines(monkeypatch, env)

    def shifted(cmd, stdin, env=None, timeout=0):
        rc, out, err, secs = Engines.run(eng, cmd, stdin, env, timeout)
        if len(eng.calls) == 1:                                              # only the first reply is mis-numbered
            ids = mangle([r["ref"] for r in eng.calls[0][1]])
            out = json.dumps({"structured_output": {"rows": [{"ref": i, "summary": GOOD} for i in ids]}})
        return rc, out, err, secs

    monkeypatch.setattr(runner, "_run", shifted)
    select(monkeypatch, "a", "b")
    assert real("--list", "all") == 0
    first = ledger(env)[0]
    assert (first["status"], first["rows_ok"], first["why"]) == ("gate_fail", 0, [[why, 4]])
    for slug in ("a", "b"):
        out = outputs(env, slug)
        assert out["1.out.json"] == {"T 1": GOOD} and out["2.out.json"] == {"T 2": GOOD}   # asked again, not mapped


def test_split_prior_counts_mix_old_and_bundle_rows(env):
    rows = [{"scope": "x", "shard": 1, "engine": "agy"}, {"scope": "x", "shard": 1, "engine": "sonnet"},
            {"scope": "x", "shard": 1, "engine": "sonnet", "members": [["x", 1, 1], ["y", 4, 2]]},
            {"scope": "y", "shard": 4, "engine": "agy", "members": [["y", 4, 2]]},
            {"engine": "sonnet", "split": True, "members": [["x", 1, 1], ["y", 4, 2]]},   # its halves count
            {"engine": "haiku", "kind": "judge", "status": "ok"}]
    env["ledger"].write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert runner.prior_ledger_counts() == (2, 3)


@pytest.mark.parametrize("limit", ["MAX_NODES", "MAX_TOKENS", "MAX_BYTES"])
def test_cap_holds_per_call(env, monkeypatch, limit):
    one_row_shards(env, monkeypatch, "a", chapters=7)
    job = runner.Run(["a"], ["agy"], {}, True, 1)
    sizes = job.size(job.load("a", [1])[0])
    value = {"MAX_NODES": 3, "MAX_TOKENS": sizes[0] * 3 + 5, "MAX_BYTES": sizes[1] * 3 + 5}[limit]
    monkeypatch.setattr(shards, limit, value)
    eng = Engines(monkeypatch, env)
    select(monkeypatch, "a")
    assert real() == 0
    assert [len(rows) for _, rows in eng.calls][:3] == [3, 3, 1]


def test_cap_claude_daily_calls(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", chapters=8)
    monkeypatch.setattr(shards, "MAX_NODES", 1)
    eng = Engines(monkeypatch, env)
    monkeypatch.setenv("JOBS_ENGINES", "haiku,agy")
    monkeypatch.setenv("JOBS_CLAUDE_DAILY_CAP", "2")
    select(monkeypatch, "a")
    assert real() == 0
    used = [e for e, _ in eng.calls]
    assert used.count("haiku") == 2 and set(used) == {"haiku", "agy"}       # then the rest goes to the other engine


def test_split_prompt_shows_no_part_refs():
    row = {"ref": "T 1", "title": "x", "children": [{"ref": "T 1:1", "text": "a", "truncated": True}],
           "notes": [{"ref": "T 1:1", "note": "h"}]}
    assert runner.prompt_row("k7q", row, "t") == {"ref": "k7q", "work": "t", "node": "T 1", "title": "x",
                                              "children": [{"text": "a", "truncated": True}], "notes": [{"note": "h"}]}


# ---------------------------------------------------------------- ids and halves
def test_ids_are_distinct_short_and_in_no_order():
    for n in range(3, 40):
        keys = [("a", f"T {i}") for i in range(n)]
        ids = runner.call_ids(keys)
        assert ids == runner.call_ids(keys) and len(set(ids)) == n
        assert all(len(i) == 3 and set(i) <= set(runner.ID_ALPHABET) and not i.isdigit() for i in ids)
        assert ids not in (sorted(ids), sorted(ids, reverse=True))
    assert runner.call_ids(keys)[0] != runner.call_ids(keys[:-1])[0]          # it depends on the call's row set


OWN = {("a", "T 1"): "alpha", ("a", "T 2"): "beta", ("b", "T 1"): "gamma", ("b", "T 2"): "delta"}


def own(engine, row):
    return f"About {OWN.get((row['work'], row['node']), 'the whole book')}."


def test_ids_catch_a_reply_that_skips_a_row_and_renumbers_the_rest(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", "b")
    eng = Engines(monkeypatch, env, own)

    def renumbering(cmd, stdin, env=None, timeout=0):
        rc, out, err, secs = Engines.run(eng, cmd, stdin, env, timeout)
        if len(eng.calls) == 1:                  # skips row 2 and counts on from the first id it was given
            rows = json.loads(out)["structured_output"]["rows"]
            del rows[1]
            first = rows[0]["ref"]
            for k, r in enumerate(rows):
                r["ref"] = str(int(first) + k) if first.isdigit() else first[:-1] + "abcd"[(
                    "abcd".find(first[-1]) + k) % 4]
            out = json.dumps({"structured_output": {"rows": rows}})
        return rc, out, err, secs

    monkeypatch.setattr(runner, "_run", renumbering)
    select(monkeypatch, "a", "b")
    assert real("--list", "all") == 0
    for (slug, node), word in OWN.items():
        assert outputs(env, slug)[f"{node[-1]}.out.json"] == {node: f"About {word}."}


def test_halves_a_bad_bundle_and_fails_only_the_bad_row(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", "b")
    eng = Engines(monkeypatch, env, own)

    def poisoned(cmd, stdin, env=None, timeout=0):
        rc, out, err, secs = Engines.run(eng, cmd, stdin, env, timeout)
        if any((r["work"], r["node"]) == ("a", "T 2") for r in eng.calls[-1][1]):
            out = json.dumps({"result": "that is not JSON"})
        return rc, out, err, secs

    monkeypatch.setattr(runner, "_run", poisoned)
    select(monkeypatch, "a", "b")
    assert real("--list", "all") == runner.EXIT_FAILED_ROWS
    failed = [json.loads(x) for x in gates.failed_rows_path().read_text().splitlines()]
    assert [(f["scope"], f["ref"], f["engines"]) for f in failed] == [("a", "T 2", ["agy", "cursor", "sonnet"])]
    for slug, n in (("a", 1), ("b", 1), ("b", 2)):
        assert outputs(env, slug)[f"{n}.out.json"] == {f"T {n}": f"About {OWN[slug, f'T {n}']}."}
        assert not gates.read_state(env["shards"] / slug, n)                 # never charged an attempt
    led = ledger(env)
    assert [(r["rows"], r.get("split", False)) for r in led][:1] == [(4, True)]
    assert sum(r.get("rows_ok", 0) for r in led) == 5                        # three good parts and both books


# ---------------------------------------------------------------- row-level acceptance
def test_good_rows_kept_and_only_failed_rows_asked_again(env, monkeypatch):
    make_scope(env["scopes"], slug="a", chapters=3)
    eng = Engines(monkeypatch, env, lambda e, r: BAD if (r["node"] == "T 2" and e == "agy") else GOOD)
    select(monkeypatch, "a")
    assert real() == 0
    assert [r["node"] for r in eng.calls[0][1]] == ["T 1", "T 2", "T 3"]
    assert eng.calls[1][0] == "cursor" and [r["node"] for r in eng.calls[1][1]] == ["T 2"]
    assert outputs(env, "a")["1.out.json"] == {"T 1": GOOD, "T 2": GOOD, "T 3": GOOD}
    assert ledger(env)[0]["rows_ok"] == 2 and ledger(env)[0]["why"] == [["meta_text", 1]]


def test_good_rows_kept_across_a_restart_of_old_outputs(env, monkeypatch):
    """The state on disk from before: finished shards stay untouched, a failed shard keeps its good rows."""
    with monkeypatch.context() as m:
        m.setattr(shards, "MAX_NODES", 3)
        make_scope(env["scopes"], slug="a", chapters=6)
        shards.make_scope("a")
    sdir = env["shards"] / "a"
    done = json.dumps({"rows": [{"ref": f"T {i}", "summary": "old one."} for i in (1, 2, 3)]})
    half = json.dumps({"rows": [{"ref": "T 4", "summary": "old four."}, {"ref": "T 5", "summary": BAD}]})
    (sdir / "1.out.json").write_text(done)
    (sdir / "2.out.json").write_text(half)
    eng = Engines(monkeypatch, env)
    select(monkeypatch, "a")
    assert real() == 0
    assert [r["node"] for r in eng.calls[0][1]] == ["T 5", "T 6"]
    assert (sdir / "1.out.json").read_text() == done
    assert outputs(env, "a")["2.out.json"] == {"T 4": "old four.", "T 5": GOOD, "T 6": GOOD}


@pytest.mark.parametrize("reply", [BAD, "", None])
def test_refusal_or_empty_row_never_returns_to_the_same_engine(env, monkeypatch, reply):
    make_scope(env["scopes"], slug="a", chapters=2)
    eng = Engines(monkeypatch, env, lambda e, r: reply if r["node"] == "T 1" else GOOD)
    select(monkeypatch, "a")
    assert real() == runner.EXIT_FAILED_ROWS
    asked = [e for e, rows in eng.calls if any(r["node"] == "T 1" for r in rows)]
    assert asked == ["agy", "cursor", "sonnet"]


def test_failed_row_does_not_block_parent_or_apply(env, monkeypatch):
    make_scope(env["scopes"], slug="a", chapters=3, notes={"T 2": "a catalogue note"})
    eng = Engines(monkeypatch, env, lambda e, r: BAD if r["node"] in ("T 1", "T 2") else GOOD)
    select(monkeypatch, "a")
    assert real() == runner.EXIT_FAILED_ROWS
    failed = [json.loads(x) for x in gates.failed_rows_path().read_text().splitlines()]
    assert sorted(f["ref"] for f in failed) == ["T 1", "T 2"] and failed[0]["why"] == ["meta_text"]
    book = [r for _, rows in eng.calls for r in rows if r["node"] == "T"][0]
    first, second, third = book["children"]                                   # parts in order, without their refs
    assert second == {"note": "a catalogue note"}                             # its note, not its text
    assert first["truncated"] and len(first["text"]) <= shards.SNIPPET_CHARS and "ref" not in first
    assert third == {"summary": GOOD}
    assert japply.apply_scope("a", scopes_dir=env["scopes"]) == 2             # T 3 and the book
    n = len(eng.calls)
    assert real() == 0 and len(eng.calls) == n                               # listed rows are not asked again


def test_split_failed_call_charges_no_row(env, monkeypatch):
    make_scope(env["scopes"], slug="a", chapters=2)
    eng = Engines(monkeypatch, env)

    def flaky(cmd, stdin, env=None, timeout=0):
        if cmd[0] == "agy":
            return 1, "", "connection reset", 0.1
        return eng.run(cmd, stdin, env, timeout)

    monkeypatch.setattr(runner, "_run", flaky)
    select(monkeypatch, "a")
    assert real() == 0
    assert [r["status"] for r in ledger(env)][:2] == ["engine_error", "ok"]
    assert outputs(env, "a")["1.out.json"] == {"T 1": GOOD, "T 2": GOOD}


def test_good_rows_kept_state_from_another_engine_list_still_runs(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", chapters=1)
    (env["shards"] / "a" / "1.state.json").write_text(json.dumps({"T 1": {"tried": [], "avoid": ["cursor"]}}))
    Engines(monkeypatch, env)
    monkeypatch.setenv("JOBS_ENGINES", "cursor")
    monkeypatch.setenv("JOBS_CURSOR_MODEL", "picked")
    select(monkeypatch, "a")
    assert runner.run(["--scope", "a", "--engine", "cursor"]) == 0
    assert outputs(env, "a")["1.out.json"] == {"T 1": GOOD}


# ---------------------------------------------------------------- quota and lock
def test_quota_wait_for_every_engine_then_finishes(env, capsys, monkeypatch):
    make_scope(env["scopes"], chapters=2)
    monkeypatch.setattr(runner, "_FAKE_QUOTA_SEEN", set())
    monkeypatch.setattr(runner, "reset_seconds", lambda detail, default=3600.0: 0.3)
    monkeypatch.setenv("JOBS_FAKE_MODE", "quota")
    monkeypatch.setenv("JOBS_FAKE_QUOTA_ONCE", "1")
    monkeypatch.setenv("JOBS_QUOTA_POLL_S", "0.05")
    monkeypatch.setenv("JOBS_MAX_QUOTA_WAIT_S", "0")
    code, lines, _ = run_fake(["--scope", "t", "--engine", "fake"], capsys)
    assert code == 0 and any("waiting" in ln for ln in lines)
    assert sum(r["status"] == "quota" for r in ledger(env)) == 2 and not any(r["engine"] == "sonnet" for r in ledger(env))


def test_a_second_real_run_is_refused(env, monkeypatch):
    make_scope(env["scopes"], slug="a")
    eng = Engines(monkeypatch, env)
    select(monkeypatch, "a")
    held = runner.take_lock()
    try:
        assert real() == runner.EXIT_LOCKED and not eng.calls
    finally:
        held.close()


# ---------------------------------------------------------------- order
def test_order_upper_and_large_unnoteed_before_small_or_noteed():
    assert runner.row_tier(2, 100, True) == 0                     # every upper-level node
    assert runner.row_tier(1, 800, False) == 0
    assert runner.row_tier(1, 799, False) == 1 and runner.row_tier(1, 5000, True) == 1


def test_order_core_then_unsummarised_categories_then_the_rest(env):
    job = runner.Run(["plain", "new", "core", "big"], ["agy"], {}, True, 1)
    job.cats = {"plain": ("Halakhah/X", False), "new": ("Kabbalah/Y", False), "core": ("Tanakh/Torah", True),
                "big": ("Halakhah/X", False)}
    job.summarised = {"Halakhah/X", "Tanakh/Torah"}
    items = [runner.Item(s, 1, "T 1", 1 if s != "big" else 0, (job.order[s], 1, 0), {}) for s in job.slugs]
    assert [i.slug for i in sorted(items, key=job.key)] == ["big", "core", "new", "plain"]


def test_order_large_nodes_are_sent_first(env, monkeypatch):
    make_scope(env["scopes"], slug="a", chapters=2, tok=500)
    make_scope(env["scopes"], slug="b", chapters=2, tok=900)
    eng = Engines(monkeypatch, env)
    select(monkeypatch, "a", "b")
    assert real() == 0
    assert [r["work"] for r in eng.calls[0][1]] == ["b", "b", "a", "a"]


# ---------------------------------------------------------------- rolling apply
def test_apply_twice_changes_nothing_and_lists_changed_scopes(env, capsys, monkeypatch):
    one_row_shards(env, monkeypatch, "a", "b")
    (env["shards"] / "a" / "1.out.json").write_text(json.dumps({"rows": [{"ref": "T 1", "summary": GOOD}]}))
    stamp, changed = env["tmp"] / "apply.stamp", env["tmp"] / "applied-scopes.txt"
    monkeypatch.setattr(japply, "selection", lambda args: ["a", "b"])
    argv = ["apply", "--list", "all", "--since", str(stamp), "--changed", str(changed)]
    assert spi_main(argv) == 0
    assert capsys.readouterr().out.splitlines() == ["changed: a", "trees: 2 applied: 1"]
    trees = {s: (env["scopes"] / f"{s}.tree.json").read_text() for s in "ab"}
    assert spi_main(argv) == 0
    assert capsys.readouterr().out.splitlines() == ["trees: 0 applied: 0"]
    assert {s: (env["scopes"] / f"{s}.tree.json").read_text() for s in "ab"} == trees
    assert changed.read_text() == "a\n"
    (env["shards"] / "b" / "2.out.json").write_text(json.dumps({"rows": [{"ref": "T 2", "summary": GOOD}]}))
    assert spi_main(argv) == 0 and changed.read_text() == "a\nb\n"


def test_apply_twice_lists_the_scopes_of_a_pass_that_died_partway(env, monkeypatch):
    one_row_shards(env, monkeypatch, "a", "b")
    for slug in "ab":
        (env["shards"] / slug / "1.out.json").write_text(json.dumps({"rows": [{"ref": "T 1", "summary": GOOD}]}))
    stamp, changed = env["tmp"] / "apply.stamp", env["tmp"] / "applied-scopes.txt"
    monkeypatch.setattr(japply, "selection", lambda args: ["a", "b"])
    argv = ["apply", "--list", "all", "--since", str(stamp), "--changed", str(changed)]
    replace = os.replace

    def die_at_b(src, dst):
        if Path(dst).name == "b.tree.json":
            raise KeyboardInterrupt
        replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(japply.os, "replace", die_at_b)
        with pytest.raises(KeyboardInterrupt):
            spi_main(argv)
    assert "a" in changed.read_text().split()                                # its tree is written: it must be listed
    assert spi_main(argv) == 0
    assert changed.read_text() == "a\nb\n"


