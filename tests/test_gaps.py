import fcntl
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from corpus import fill as fl
from corpus import gen
from index import trees
from jobs import shards as js
from scripts import swap as sw

SCHEMA = {"title": "Test Work", "heTitle": "עבודה",
          "schema": {"nodeType": "JaggedArrayNode", "depth": 2, "addressTypes": ["Perek", "Integer"]}}
LONG = "one two three four five six seven eight nine ten"


def test_fill_takes_only_what_is_missing():
    chosen = [["a", ""], [], "lumped"]
    merged = [["X", "b"], ["c"], ["d"]]
    out, stats, added, refused = fl.fill(chosen, merged, gen.clean_text)
    assert out == [["a", "b"], ["c"], "lumped"]
    assert [type(out[0][0]), type(out[0][1])] == [str, fl.Filled]
    assert stats == {"added": 2, "mismatch": 1, "duplicate": 0}
    assert refused == [((2, 0), "mismatch")]


def test_fill_skips_text_already_present_under_another_index():
    chosen = [[LONG + " eleven twelve", ""]]
    merged = [["whatever", "six seven eight nine ten eleven twelve"]]
    out, stats, _, _ = fl.fill(chosen, merged, gen.clean_text)
    assert out is chosen
    assert stats == {"added": 0, "mismatch": 0, "duplicate": 1}


def test_fill_walks_schema_dicts_and_missing_nodes():
    out, stats, added, _ = fl.fill({"Intro": []}, {"Intro": ["i"], "Gate": [["g"]]}, gen.clean_text)
    assert out == {"Intro": ["i"], "Gate": [["g"]]}
    assert added == [("Intro", 0), ("Gate", 0, 0)]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A snapshot with one two-chapter work whose chosen version lacks one segment of chapter 2."""
    snap, cache, data = tmp_path / "snap", tmp_path / "cache", tmp_path / "data"
    he_rel, m_rel = "json/T/Test Work/Hebrew/v.json", "json/T/Test Work/Hebrew/merged.json"
    files = {}
    for root, rel, obj in ((snap, "schemas/Test_Work.json", SCHEMA),
                           (snap, he_rel, {"text": [["אחד", "שתים"], ["שלש"]]}),
                           (cache, m_rel, {"text": [["x", "y"], ["z", "ארבע"]]})):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        files[rel] = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    work = {"title": "Test Work", "hebrew": {"path": he_rel, "versionTitle": "v"}, "english": {"path": None}}
    cfg = tmp_path / "fills.json"
    cfg.write_text(json.dumps({"works": {}, "files": {}}))
    monkeypatch.setenv("SPI_FILLS", str(cfg))
    monkeypatch.setenv("SPI_MERGED_CACHE", str(cache))

    def build(out):
        gen.generate_work(work, out, snap, {"files": files}, force=True)
        for md in Path(out).glob("*.md"):
            trees.write_scope_tree(md)

    scopes = data / "scopes"
    build(scopes)
    slug = gen.work_slug("Test Work")
    before = {p.name: p.read_bytes() for p in scopes.iterdir()}
    cfg.write_text(json.dumps({"works": {"Test Work": {"hebrew": {
        "path": m_rel, "sha256": hashlib.sha256((cache / m_rel).read_bytes()).hexdigest()}}}, "files": {}}))
    staging = tmp_path / "staging"
    build(staging)
    # the live job has summarised both chapters; chapter 1 also carries a note
    sdir = data / "shards" / slug
    sdir.mkdir(parents=True)
    rows = [{"ref": f"Test Work {i}", "children": [], "notes": []} for i in (1, 2)]
    (sdir / "1.in.json").write_text(json.dumps({"scope": slug, "shard": 1, "level": 1,
                                                 "notes_sha": js.notes_sha(rows), "rows": rows}))
    (sdir / "1.out.json").write_text(json.dumps({"rows": [{"ref": r["ref"], "summary": "S " + r["ref"]}
                                                          for r in rows]}))
    tree = json.loads((scopes / f"{slug}.tree.json").read_text())
    for n in sw.walk(tree["structure"]):
        if n["title"] in ("Test Work 1", "Test Work 2"):
            n["summary"] = n["prefix_summary"] = "S " + n["title"]
    (scopes / f"{slug}.tree.json").write_text(json.dumps(tree))
    return {"data": data, "staging": staging, "slug": slug, "before": before, "backup": tmp_path / "backup"}


def snapshot_of(d):
    return {str(p.relative_to(d)): p.read_bytes() for p in Path(d).rglob("*") if p.is_file()}


def test_generator_records_the_source_of_each_filled_leaf(world):
    rows = [json.loads(l) for l in (world["staging"] / f"{world['slug']}.sidecar.jsonl").read_text().splitlines()]
    versions = {r["ref"]: r["he_version"] for r in rows if r["leaf"]}
    assert versions == {"Test Work 1:1": "v", "Test Work 1:2": "v", "Test Work 2:1": "v", "Test Work 2:2": "merged"}
    md = (world["staging"] / f"{world['slug']}.md").read_text()
    assert "שלש" in md and "ארבע" in md and "\nx\n" not in md


def test_swap_dry_run_writes_nothing(world):
    before = snapshot_of(world["data"])
    t = sw.swap(world["data"], world["staging"], world["backup"], dry_run=True)
    assert (t["works"], t["summaries_kept"], t["summaries_invalidated"], t["errors"]) == (1, 1, 1, 0)
    assert snapshot_of(world["data"]) == before and not world["backup"].exists()


def test_swap_keeps_unchanged_summaries_and_drops_stale_ones(world):
    slug, data = world["slug"], world["data"]
    sw.swap(data, world["staging"], world["backup"], cards=False)
    out = json.loads((data / "shards" / slug / "1.out.json").read_text())
    inp = json.loads((data / "shards" / slug / "1.in.json").read_text())
    assert [r["ref"] for r in out["rows"]] == ["Test Work 1"] == [r["ref"] for r in inp["rows"]]
    assert inp["notes_sha"] == js.notes_sha(inp["rows"])
    nodes = sw.tree_nodes(data / "scopes", slug)
    assert nodes["Test Work 1"]["summary"] == "S Test Work 1" and "summary" not in nodes["Test Work 2"]
    assert "Test Work 2:2" in nodes
    assert (world["backup"] / "keyword-refresh.txt").read_text() == slug + "\n"
    assert (world["backup"] / "scopes" / f"{slug}.md").read_bytes() == world["before"][f"{slug}.md"]
    assert not sw.journal_path(data).exists() and not list(data.rglob("*.swap"))
    again = sw.swap(data, world["staging"], world["backup"] / "2", dry_run=True)
    assert again["works"] == 0


def test_swap_rolls_back_a_work_when_a_rename_fails(world, monkeypatch):
    before = snapshot_of(world["data"])
    real, calls = sw.os.replace, []

    def broken(a, b):
        calls.append(b)
        if len(calls) == 3:
            raise OSError("disk")
        real(a, b)

    monkeypatch.setattr(sw.os, "replace", broken)
    t = sw.swap(world["data"], world["staging"], world["backup"], cards=False)
    assert t["errors"] == 1
    assert snapshot_of(world["data"]) == before


def test_a_key_that_is_a_siblings_title_is_not_borrowed():
    child = {"key": "B", "titles": [{"lang": "en", "text": "A", "primary": True}]}
    assert gen._pick({"B": ["b"]}, child, {"A", "B"}) == (None, None)
    assert gen._pick({"B": ["b"]}, child, {"A"}) == (["b"], "B")


def test_a_keyed_container_typed_as_an_array_is_generated():
    leaf = {"nodeType": "JaggedArrayNode", "depth": 1, "titles": [{"lang": "en", "text": "Shabbat", "primary": True}]}
    schema = {"nodeType": "JaggedArrayNode", "depth": 1, "nodes": [leaf],
              "titles": [{"lang": "en", "text": "Talmud", "primary": True}]}
    root, warnings = gen.Node(ref="W", kind="root"), []
    gen.add_schema_node(root, schema, {"Shabbat": ["טקסט"]}, None, "W", "", False, warnings, is_root=True)
    gen.sp.finalize_tree(root)
    assert [n.ref for n, _ in gen.sp.walk(root) if n.leaf] == ["W, Shabbat 1"] and not warnings


def test_coverage_counts_a_short_work_as_partial_until_it_is_swapped(world):
    from scripts import coverage as cov
    works = [{"title": "Test Work"}]
    expected = {"Test Work": {"hebrew": {"expect": 4}}}
    assert cov.partial_works(world["data"], works, expected)[0] == [{"title": "Test Work", "missing": {"hebrew": 1}}]
    documented = {"Test Work": {"hebrew": {"expect": 4, "documented": {"not-in-schema": 1}}}}
    assert cov.partial_works(world["data"], works, documented) == ([], 1)
    sw.swap(world["data"], world["staging"], world["backup"], cards=False)
    assert cov.partial_works(world["data"], works, expected)[0] == []


def library(world, root):
    """A fresh copy of the live data with notes and card files; returns (data, backup)."""
    data = root / "data"
    shutil.copytree(world["data"], data)
    row = {"ref": "Test Work 1", "scopes": [world["slug"], "gone"]}
    (data / "notes.jsonl").write_text(json.dumps(row) + "\n")
    (data / "scope_tree.json").write_text("old tree")
    return data, root / "backup"


@pytest.fixture
def fake_cards(monkeypatch):
    from index import scopes

    def run_scopes(name, data_dir=None, out_dir=None):
        for f in ("scope_tree.json", "cards.jsonl"):
            sw.write_atomic(data_dir / f, "".join(sorted(p.name for p in out_dir.iterdir())))

    monkeypatch.setattr(scopes, "run_scopes", run_scopes)


def killed(run, patch):
    """Run in a forked child that `patch` kills without any cleanup. True if it was killed."""
    pid = os.fork()
    if pid == 0:
        try:
            patch()
            run()
        except BaseException:
            os._exit(1)
        os._exit(0)
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert code in (0, 9)
    return code == 9


def kill_at(module, name, n, half=False):
    def patch():
        real, calls = getattr(module, name), []

        def fn(*a, **k):
            calls.append(1)
            if len(calls) == n:
                if half:        # part of the copy is on disk when the process dies
                    a[1].write(a[0].read()[:5])
                    a[1].flush()
                os._exit(9)
            return real(*a, **k)

        setattr(module, name, fn)
    return patch


def end_state(data, backup):
    return (snapshot_of(data), (backup / "keyword-refresh.txt").read_text(),
            (backup / "added-files.txt").read_text())


def restore(data, backup):
    """What the documented rollback command does."""
    added = (backup / "added-files.txt").read_text().splitlines()
    for p in backup.rglob("*"):
        rel = p.relative_to(backup)
        if p.is_file() and p.name not in ("added-files.txt", "keyword-refresh.txt") and not p.name.endswith(".part"):
            (data / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, data / rel)
    for name in ("scope_tree.json", "cards.jsonl"):
        if (data / (name + ".pre-swap")).exists():
            shutil.copy2(data / (name + ".pre-swap"), data / name)
            (data / (name + ".pre-swap")).unlink()
    for rel in added:
        (data / rel).unlink(missing_ok=True)


@pytest.mark.parametrize("module,name,half", [(sw.os, "replace", False), (sw.shutil, "copyfileobj", True),
                                              (sw, "remap_notes", False), (sw, "prune_empty", False)])
def test_a_rerun_after_a_kill_ends_like_an_uninterrupted_swap(world, tmp_path, fake_cards, module, name, half):
    data, backup = library(world, tmp_path / "ref")
    original = snapshot_of(data)
    sw.swap(data, world["staging"], backup)
    assert not sw.run_path(data).exists()
    want = end_state(data, backup)
    assert want[1] == world["slug"] + "\n" and "cards.jsonl" in want[2].split()
    restore(data, backup)
    assert snapshot_of(data) == original

    for n in range(1, 100):
        data, backup = library(world, tmp_path / str(n))
        if not killed(lambda: sw.swap(data, world["staging"], backup), kill_at(module, name, n, half)):
            break
        sw.swap(data, world["staging"], backup.parent / "second")      # a re-run gets a new default folder
        used = backup if (backup / "keyword-refresh.txt").exists() else backup.parent / "second"
        got = end_state(data, used)
        assert got[0] == want[0] and got[1:] == want[1:], (name, n)
        restore(data, used)
        assert snapshot_of(data) == original, (name, n)
    assert n > 1


@pytest.mark.parametrize("lock", [0, 1])
def test_a_live_swap_refuses_a_held_lock_and_holds_all_of_them(world, tmp_path, monkeypatch, lock):
    monkeypatch.setenv("JOBS_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("JOBS_LOCK", str(tmp_path / "work" / "runner.lock"))
    monkeypatch.setattr(sw, "REPO", tmp_path)
    monkeypatch.setattr(sw, "job_running", lambda: [])
    paths = sw.writer_locks()
    assert [p.name for p in paths] == ["apply.lock", "runner.lock"]
    args = ["--data", str(world["data"]), "--staging", str(world["staging"]),
            "--backup", str(world["backup"]), "--no-cards"]

    def free(p):
        with open(p, "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
        return True

    before = snapshot_of(world["data"])
    paths[lock].parent.mkdir(parents=True, exist_ok=True)
    with open(paths[lock], "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        assert sw.main(args) == 4
        assert snapshot_of(world["data"]) == before
    seen, real = [], sw.swap

    def spy(*a, **k):
        seen.extend(free(p) for p in paths)
        return real(*a, **k)

    monkeypatch.setattr(sw, "swap", spy)
    assert sw.main(args) == 0
    assert seen == [False] * 2 and all(free(p) for p in paths)


def test_swap_takes_a_work_whose_words_stay_and_whose_version_changes(world):
    side = f"{world['slug']}.sidecar.jsonl"
    for p in world["staging"].iterdir():
        p.write_bytes((world["data"] / "scopes" / p.name).read_bytes())
    assert sw.swap(world["data"], world["staging"], world["backup"], dry_run=True)["works"] == 0
    text = (world["staging"] / side).read_text(encoding="utf-8")
    (world["staging"] / side).write_text(text.replace('"he_version": "v"', '"he_version": "w"'), encoding="utf-8")
    t = sw.swap(world["data"], world["staging"], world["backup"], dry_run=True)
    assert (t["works"], t["summaries_kept"], t["summaries_invalidated"]) == (1, 2, 0)
