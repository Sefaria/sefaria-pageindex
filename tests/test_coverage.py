"""Coverage audit: fast tests on small fake listings and data dirs (no real data is read here)."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import coverage as cov  # noqa: E402


def fake_index(*paths):
    return cov.ListingIndex({p: 1 for p in paths})


def empty_work(title, prefix, categories=("Halakhah",)):
    return {"title": title, "prefix": prefix, "categories": list(categories),
            "hebrew": {"source": "none"}, "english": {"source": "none"}}


def test_empty_with_no_export_files_is_no_version():
    idx = fake_index("json/Other/Work/English/merged.json")
    e = cov.classify_empty(empty_work("Nothing Here", "json/Reference/Dictionary/Nothing Here/"), idx)
    assert e["fault"] is False
    assert e["text_we_could_add"] is False
    assert e["reason"].startswith("export has no version")
    assert e["evidence"]


def test_text_under_the_prefix_is_a_generator_fault():
    prefix = "json/Musar/Modern/Some Work/"
    idx = fake_index(prefix + "Hebrew/merged.json")
    e = cov.classify_empty(empty_work("Some Work", prefix), idx)
    assert e["fault"] is True
    assert e["text_we_could_add"] is True
    assert e["evidence"] == [prefix + "Hebrew/merged.json"]


def test_title_under_another_category_path_is_a_generator_fault():
    idx = fake_index("json/Musar/Acharonim/Some Work/Hebrew/merged.json")
    e = cov.classify_empty(empty_work("Some Work", "json/Musar/Modern/Some Work/"), idx)
    assert e["fault"] is True
    assert e["text_we_could_add"] is True
    assert e["evidence"] == ["json/Musar/Acharonim/Some Work/Hebrew/merged.json"]


def test_absent_title_with_export_text_is_addable():
    idx = fake_index("json/Halakhah/Modern/Peninei/Giyur/Hebrew/x.json")
    a = cov.classify_absent("Giyur", {"categories": ["Halakhah"]}, idx, [])
    assert a["export_paths"] == 1
    assert a["text_we_could_add"] is True


def test_absent_collection_node_without_text():
    idx = fake_index("json/Other/x.json")
    a = cov.classify_absent("Collection", {"categories": ["Tanakh"], "isCollection": True}, idx, [])
    assert a["is_collection"] is True
    assert a["export_paths"] == 0
    assert a["text_we_could_add"] is False
    assert a["evidence"]


def test_toc_nodes_walks_nested_contents_and_keeps_first():
    toc = [{"title": "A", "categories": ["X"], "contents": [
        {"title": "B", "categories": ["X", "Y"], "contents": []},
        {"title": "A", "categories": ["Z"]}]}]
    nodes = cov.toc_nodes(toc)
    assert set(nodes) == {"A", "B"}
    assert nodes["A"]["categories"] == ["X"]


def test_scope_checks_counts_and_missing(tmp_path, monkeypatch):
    data = tmp_path / "data"
    scopes = data / "scopes"
    scopes.mkdir(parents=True)
    (data / "cards.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"level": "work"}, {"level": "sub-scope"}, {"level": "sub-scope"}, {"level": "corpus"}]) + "\n")
    slug = cov.work_slug("Zeta Fixture Work")
    rec = {"stub": False, "scopes": [
        {"slug": slug, "file": slug + ".md", "sidecar": slug + ".sidecar.jsonl"},
        {"slug": slug + "-b", "file": slug + "-b.md", "sidecar": slug + "-b.sidecar.jsonl"}]}
    (scopes / f"{slug}.scopes.json").write_text(json.dumps(rec))
    for name in [slug + ".md", slug + ".sidecar.jsonl", slug + ".tree.json",
                 slug + "-b.md", slug + "-b.sidecar.jsonl"]:
        (scopes / name).write_text("x")
    works = [{"title": "Zeta Fixture Work"}]
    counts = cov.scope_checks(data, works, resolved_empty_titles=set())
    assert counts["work_cards"] == 1
    assert counts["sub_scope_cards"] == 2
    assert counts["scope_records"] == 2
    assert counts["markdown"] == 2
    assert counts["sidecar"] == 2
    assert counts["tree"] == 1
    assert counts["missing"] == 1
    assert counts["stub_mismatch"] == []


def test_scope_checks_flags_stub_mismatch(tmp_path):
    data = tmp_path / "data"
    (data / "scopes").mkdir(parents=True)
    (data / "cards.jsonl").write_text("")
    slug = cov.work_slug("Stub Fixture")
    (data / "scopes" / f"{slug}.scopes.json").write_text(json.dumps({"stub": True, "scopes": []}))
    counts = cov.scope_checks(data, [{"title": "Stub Fixture"}], resolved_empty_titles=set())
    assert counts["stub_mismatch"] == ["Stub Fixture"]
