import json
from pathlib import Path

import pytest

from corpus import select as sel
from corpus import snapshot as snap
from corpus.bucket import parse_listing

P = "json/Tanakh/Torah/Genesis/"
MEMBERS = [
    {"title": "Zed", "categories": ["Chasidut"], "gcs_prefix": "gs://sefaria-export/json/Chasidut/Zed/"},
    {"title": "Genesis", "categories": ["Tanakh", "Torah"], "gcs_prefix": "gs://sefaria-export/" + P},
    {"title": "Gone", "categories": ["Musar"], "gcs_prefix": "gs://sefaria-export/json/Musar/Gone/"},
    {"title": "Mid", "categories": ["Halakhah", "Mishneh Torah", "Commentary"],
     "gcs_prefix": "gs://sefaria-export/json/Halakhah/Mid/"},
    {"title": "Nov", "categories": ["Halakhah", "Modern"], "gcs_prefix": "gs://sefaria-export/json/Halakhah/Nov/"},
]
VERSIONS = {
    "Genesis": {"status": "ok", "versionTitle": "Miqra", "gs_path": "gs://sefaria-export/" + P + "Hebrew/Miqra.json"},
    "Zed": {"status": "no_source_version", "versionTitle": "", "gs_path": ""},
    "Gone": {"status": "ok", "versionTitle": "Old", "gs_path": "gs://sefaria-export/json/Musar/Gone/Hebrew/Old.json"},
    "Mid": {"status": "no_source_version", "versionTitle": "", "gs_path": ""},
    "Nov": {"status": "no_source_version", "versionTitle": "", "gs_path": ""},
}
LISTING = {
    P + "Hebrew/Miqra.json": 10,
    P + "English/merged.json": 7,
    "json/Chasidut/Zed/Hebrew/merged.json": 5,
    "json/Musar/Gone/Hebrew/merged.json": 4,
}


def works():
    return sel.build_works(MEMBERS, VERSIONS, LISTING)


def test_listing_parse():
    txt = "  12  2026-11-01T00:00:00Z  gs://sefaria-export/a/b c.json\nTOTAL: 1 objects, 12 bytes\ngs://sefaria-export/dir/:\n"
    assert parse_listing(txt) == {"a/b c.json": 12}


def test_ordering_core_first_then_manifest_order():
    assert [w["title"] for w in works()] == ["Genesis", "Mid", "Zed", "Gone", "Nov"]


def test_version_rule():
    by = {w["title"]: w for w in works()}
    assert by["Genesis"]["hebrew"]["source"] == "pinned"
    assert by["Genesis"]["english"] == {"path": P + "English/merged.json", "source": "merged"}
    assert by["Zed"]["hebrew"]["source"] == "merged-fallback"
    assert by["Zed"]["hebrew"]["versionTitle"] == sel.SENT_MERGED
    assert by["Mid"]["hebrew"]["source"] == "none" and by["Mid"]["hebrew"]["path"] is None
    assert by["Mid"]["english"]["source"] == "none"
    # the pinned version vanished from the bucket: merged is used, the choice stays recorded
    assert by["Gone"]["hebrew"]["source"] == "merged-fallback"
    assert by["Gone"]["hebrew"]["pinned_path"].endswith("Old.json")
    assert sel.line(by["Gone"]) == "Gone\tOld"


def test_core_rule():
    assert sel.is_core(["Tanakh", "Rishonim on Tanakh"])
    assert sel.is_core(["Talmud", "Bavli", "Seder Moed"])
    assert not sel.is_core(["Talmud", "Yerushalmi"])
    assert sel.is_core(["Halakhah", "Shulchan Arukh", "Commentary"])
    assert not sel.is_core(["Halakhah", "Tur"])


def test_write_lists_and_compare(tmp_path, monkeypatch):
    w = works()
    monkeypatch.setattr(sel, "STRESS", ["Genesis"])
    sel.write_lists(w, tmp_path)
    assert (tmp_path / "works.all.txt").read_text().splitlines()[0] == "Genesis\tMiqra"
    assert sel.read_list("core", tmp_path) == [("Genesis", "Miqra"), ("Mid", sel.SENT_NONE)]
    table = {t: {"status": v["status"], "versionTitle": v["versionTitle"]} for t, v in VERSIONS.items()}
    assert sel.compare_versions(tmp_path, table) == []
    table["Genesis"]["versionTitle"] = "Other"
    diffs = sel.compare_versions(tmp_path, table)
    assert diffs and "Genesis" in diffs[0]


def make_dest(tmp_path):
    dest = tmp_path / "snap"
    for p, n in {"a/x.json": 3, "a/y.json": 4}.items():
        (dest / p).parent.mkdir(parents=True, exist_ok=True)
        (dest / p).write_bytes(b"z" * n)
    return dest


def test_missing_files_and_skip_existing(tmp_path):
    dest = make_dest(tmp_path)
    need = {"a/x.json": 3, "a/y.json": 99, "a/z.json": 1}
    assert snap.missing_files(dest, need) == {"a/y.json": 99, "a/z.json": 1}  # wrong size and absent


def test_download_skips_nothing_extra_and_resumes(tmp_path):
    dest = tmp_path / "snap"
    calls = []

    def fake(p, d, expected):
        calls.append(p)
        (Path(d) / p).parent.mkdir(parents=True, exist_ok=True)
        (Path(d) / p).write_bytes(b"x" * (expected or 0))
        return p, None

    need = {"q/1.json": 2, "q/2.json": 3}
    done, failed = snap.download(snap.missing_files(dest, need), dest, workers=2, fetcher=fake)
    assert (done, failed) == (2, {}) and sorted(calls) == ["q/1.json", "q/2.json"]
    calls.clear()
    assert snap.missing_files(dest, need) == {}
    done, failed = snap.download(snap.missing_files(dest, need), dest, fetcher=fake)
    assert done == 0 and calls == []


def test_disk_guard():
    assert snap.disk_guard(free_bytes=100, need_bytes=40) is None
    assert snap.disk_guard(free_bytes=100, need_bytes=50) is None
    msg = snap.disk_guard(free_bytes=100, need_bytes=51)
    assert msg and "not enough free disk" in msg


def test_manifest_and_verify(tmp_path):
    dest = make_dest(tmp_path)
    (dest / "last_export.txt").write_text("2026-11-01T00:39:57.367435\n")
    need = {"a/x.json": 3, "a/y.json": 4, "last_export.txt": None}
    man = snap.build_manifest(dest, need, works(), "all")
    assert man["last_export"] == "2026-11-01T00:39:57.367435"
    assert man["files"]["a/x.json"]["bytes"] == 3 and len(man["files"]["a/x.json"]["sha256"]) == 64
    assert man["works"]["Genesis"]["hebrew"]["source"] == "pinned"
    assert "merged" in man["version_rule"]
    (dest / "MANIFEST.json").write_text(json.dumps(man))
    assert snap.verify(dest) == (3, 0, 0)
    (dest / "a/x.json").write_bytes(b"BAD")           # same size, different content
    (dest / "a/y.json").unlink()                       # missing
    assert snap.verify(dest) == (1, 1, 1)


def test_run_verify_exit_code(tmp_path, capsys):
    dest = make_dest(tmp_path)
    need = {"a/x.json": 3}
    (dest / "MANIFEST.json").write_text(json.dumps(snap.build_manifest(dest, need, works(), "all")))
    assert snap.run_snapshot("all", dest=dest, do_verify=True) == 0
    assert "verified: 1 mismatched: 0 missing: 0" in capsys.readouterr().out
    (dest / "a/x.json").unlink()
    assert snap.run_snapshot("all", dest=dest, do_verify=True) == 1
    assert "verified: 0 mismatched: 0 missing: 1" in capsys.readouterr().out


def test_plan_files_includes_fixed_and_work_files():
    other = {"table_of_contents.json": 1, "last_export.txt": 2, "schemas/A.json": 3, "links/l.csv": 4, "misc/x": 9}
    need = snap.plan_files(works(), other, LISTING)
    assert "misc/x" not in need and need["schemas/A.json"] == 3
    assert need[P + "Hebrew/Miqra.json"] == 10 and need[P + "English/merged.json"] == 7
    assert "json/Chasidut/Zed/Hebrew/merged.json" in need
