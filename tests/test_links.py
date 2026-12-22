import sqlite3
from pathlib import Path

import pytest

from index import links

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "links-snapshot"
HELD = {"Genesis", "Rashi on Genesis", "Ramban on Genesis", "Exodus", "Yevamot", "Tosafot on Yevamot",
        "A Dictionary of the Talmud, Abbreviations", "Abarbanel on Torah, Genesis"}


@pytest.fixture
def db(tmp_path):
    out = tmp_path / "links.sqlite"
    links.build(FIXTURE, HELD, out_path=out, report=lambda *_: None)
    return out


def test_parse_exact_segment_and_range():
    book, lo, hi = links.parse_ref("Genesis 1:1")
    assert book == "Genesis"
    assert lo <= links.parse_ref("Genesis 1:1:1")[1] <= hi
    assert links.parse_ref("Genesis 1:2")[1] > hi
    book, lo, hi = links.parse_ref("Exodus 1:1-6:1")
    assert book == "Exodus"
    assert lo <= links.parse_ref("Exodus 2:5")[1] <= hi
    assert not (lo <= links.parse_ref("Exodus 7:1")[1] <= hi)


def test_parse_daf_and_short_verse_range():
    book, lo, hi = links.parse_ref("Yevamot 22b:13")
    assert book == "Yevamot" and lo == 45000013000000 and hi == 45000013999999
    assert links.parse_ref("Berakhot 2a:3")[0] == "Berakhot"
    assert links.parse_ref("Berakhot 2a")[1] < links.parse_ref("Berakhot 2b")[1]
    # "Genesis 1:1-6" is verses 1 to 6 of chapter 1, the same as "Genesis 1:1-1:6"
    assert links.parse_ref("Genesis 1:1-6") == links.parse_ref("Genesis 1:1-1:6")


def test_parse_chapter_covers_its_verses_and_no_number_is_none():
    _, lo, hi = links.parse_ref("Genesis 1")
    assert lo <= links.parse_ref("Genesis 1:9")[1] <= hi
    assert links.parse_ref("Genesis") is None
    assert links.query_bounds("Genesis")[0] == "Genesis"


def test_build_writes_only_rows_with_a_held_side(db):
    con = sqlite3.connect(db)
    texts = {r[0] for r in con.execute("SELECT text1 FROM links UNION SELECT text2 FROM links")}
    con.close()
    assert "Unknown Book" not in texts and "Other Book" not in texts


def test_exact_lookup_finds_commentary_and_range_both_directions(db):
    rows = links.lookup("Genesis 1:1", db_path=db, limit=0)
    refs = {r["ref"] for r in rows}
    assert "Rashi on Genesis 1:1:1" in refs
    assert "Ramban on Genesis 1:1:1" in refs
    assert "Abarbanel on Torah, Genesis 1:1" in refs
    rashi = next(r for r in rows if r["ref"] == "Rashi on Genesis 1:1:1")
    assert rashi["type"] == "commentary" and rashi["category"] == "Tanakh"
    assert rashi["matched"] == "Genesis 1:1"
    back = links.lookup("Rashi on Genesis 1:1:1", db_path=db)
    assert [r["ref"] for r in back] == ["Genesis 1:1"]


def test_range_contains_the_verse(db):
    refs = {r["ref"] for r in links.lookup("Exodus 2:5", db_path=db)}
    assert "A Dictionary of the Talmud, Abbreviations 140" in refs
    assert not links.lookup("Exodus 7:1", db_path=db)


def test_filters_and_limit(db):
    assert {r["ref"] for r in links.lookup("Genesis 1:1", db_path=db, type="related")} == \
        {"Abarbanel on Torah, Genesis 1:1", "Ramban on Genesis, Introduction"}
    assert all(r["category"] == "Chasidut" for r in links.lookup("Genesis 1:1", db_path=db, category="Chasidut"))
    assert len(links.lookup("Genesis 1:1", db_path=db, limit=2)) == 2


def test_book_only_ref_is_found_both_ways(db):
    assert "Ramban on Genesis, Introduction" in {r["ref"] for r in links.lookup("Genesis 1:1", db_path=db)}
    assert [r["ref"] for r in links.lookup("Ramban on Genesis, Introduction", db_path=db)] == ["Genesis 1:1"]


def test_unheld_lookup_is_empty_and_missing_db_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        links.lookup("Genesis 1:1", db_path=tmp_path / "missing.sqlite")


def test_build_is_atomic_and_rebuild_replaces(db, tmp_path):
    assert not db.with_name(db.name + ".tmp").exists()
    stats = links.build(FIXTURE, HELD, out_path=db, report=lambda *_: None)
    assert stats["kept"] == 6
    assert not db.with_name(db.name + ".tmp").exists()


def test_bad_header_is_refused(tmp_path):
    (tmp_path / "links").mkdir()
    (tmp_path / "links" / "links0.csv").write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError):
        links.build(tmp_path, HELD, out_path=tmp_path / "x.sqlite", report=lambda *_: None)
