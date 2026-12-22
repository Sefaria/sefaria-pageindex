"""Step 4 prototype gate: six real works through the generator and the vendored PageIndex parser, plus the thin
Parasha tree of Genesis. Needs the snapshot (see SPI_SOURCE_DIR) and writes prototype markdown into a temporary folder."""
import json
import shutil
import re
import tempfile
from pathlib import Path

import pytest

from corpus import gen, validate as val
from corpus.snapshot import DEFAULT_DEST
from index import trees

OUT = Path(tempfile.mkdtemp(prefix="proto-"))     # never data/scopes: it is the live data

pytestmark = pytest.mark.skipif(not (DEFAULT_DEST / "MANIFEST.json").exists() and not gen.REPO_MANIFEST.exists(),
                                reason="snapshot not present")

# (work title, scope file stem, expected nodes, expected depth)
PROTOTYPES = [
    ("Genesis", "genesis", 1584, 3),
    ("Rashi on Genesis", "rashi-on-genesis", 3141, 4),
    ("Berakhot", "berakhot", 2875, 3),
    ("Berakhot", "berakhot-by-perek", 2759, 3),
    ("Tosafot on Berakhot", "tosafot-on-berakhot", 1064, 4),
    ("Mishneh Torah, Prayer and the Priestly Blessing", "mishneh-torah-prayer-and-the-priestly-blessing", 256, 3),
]


def _work(title):
    from corpus import select as sel
    resolved = {w["title"]: w for w in json.loads(
        (sel.CONFIG / "works.resolved.json").read_text(encoding="utf-8"))["works"]}
    return resolved[title]


@pytest.fixture(scope="module")
def generated():
    done = {}

    def get(title):
        if title not in done:
            done[title] = gen.generate_work(_work(title), OUT)     # skips when current
        return done[title]
    return get


def _sidecar(stem, out=None):
    return [json.loads(l) for l in ((out or OUT) / f"{stem}.sidecar.jsonl").read_text(encoding="utf-8").split("\n") if l]


def _flat(structure, depth=1):
    for n in structure:
        yield n, depth
        yield from _flat(n.get("nodes", []), depth + 1)


def _ranges(flat, nlines):
    """(start, end) of each node of a document-order [(node, depth)] list: the end is the line before the next
    node of the same or a shallower depth (the last ones run to the end of the file)."""
    out = []
    for i, (n, d) in enumerate(flat):
        end = nlines
        for m, dm in flat[i + 1:]:
            if dm <= d:
                end = m["line_num"] - 1
                break
        out.append((n["line_num"], end))
    return out


@pytest.mark.parametrize("title,stem,nodes,depth", PROTOTYPES, ids=[p[1] for p in PROTOTYPES])
def test_prototype(generated, tmp_path, title, stem, nodes, depth):
    generated(title)
    md = OUT / f"{stem}.md"
    assert md.exists(), f"{md} not generated"
    tree = trees.build_tree(md)
    flat = list(_flat(tree["structure"]))
    rows = _sidecar(stem)
    assert len(flat) == nodes
    assert len(rows) == nodes
    assert max(d for _, d in flat) == depth
    assert [n["title"] for n, _ in flat] == [r["ref"] for r in rows]
    assert [d for _, d in flat] == [r["level"] for r in rows]
    nlines = len(md.read_text(encoding="utf-8").splitlines())
    assert _ranges(flat, nlines) == [(r["line_start"], r["line_end"]) for r in rows]
    assert [n["node_id"] for n, _ in flat] == [f"{i:04d}" for i in range(nodes)]
    assert val.validate_file(md) == []
    # write_tree is exercised on a copy: the real data/scopes trees carry notes and summaries that a rebuild drops
    copy = tmp_path / md.name
    shutil.copyfile(md, copy)
    out = trees.write_tree(copy)
    assert json.loads(out.read_text(encoding="utf-8"))["structure"] == tree["structure"]


def test_parasha_tree(tmp_path):
    work = _work("Genesis")
    # generated into a temp dir so the real data/scopes files (and their tree) are never rewritten
    r = gen.generate_alt_ref_tree(work, "Parasha", out_dir=tmp_path)
    assert (r["sections"], r["leaves"], r["nodes"]) == (12, 84, 97)
    md = tmp_path / "genesis-by-parasha.md"
    tree = trees.build_tree(md)
    top = tree["structure"]
    assert len(top) == 1 and top[0]["title"] == "Genesis (by Parasha)"
    parashot = top[0]["nodes"]
    assert len(parashot) == 12 and all(p["title"].startswith("Parashat ") for p in parashot)
    aliyot = [a for p in parashot for a in p["nodes"]]
    assert len(aliyot) == 84
    assert all(re.fullmatch(r"Aliyah \d+ \(Genesis \d+:\d+-(?:\d+:)?\d+\)", a["title"]) for a in aliyot)
    assert all(re.fullmatch(r"Parashat .+ \(Genesis \d+:\d+-\d+:\d+\)", p["title"]) for p in parashot)
    assert len(list(_flat(top))) == 97
    # bodies list verse refs only, and together cover every verse of Genesis once, in order
    lines = md.read_text(encoding="utf-8").split("\n")
    verses = []
    for a in aliyot:
        body = lines[a["line_num"] + 1]
        refs = body.split(", ")
        assert all(re.fullmatch(r"Genesis \d+:\d+", x) for x in refs), a["title"]
        verses += refs
    genesis_leaves = [r["ref"] for r in _sidecar("genesis") if r["leaf"]]
    assert verses == genesis_leaves
    rows = _sidecar("genesis-by-parasha", tmp_path)
    assert [n["title"] for n, _ in _flat(top)] == [x["ref"] for x in rows]
    assert val.validate_file(md) == []
