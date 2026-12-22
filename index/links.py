"""Link graph: streams the Sefaria links snapshot into build/links.sqlite and answers lookups by ref.

Each kept CSV row becomes one `links` row with both citations. Each citation that parses as a ref becomes
two `ends` rows (one per side) holding its book and an inclusive key range, so a lookup for "Genesis 1:1"
finds exact citations, citations of a segment inside it, and ranges such as "Exodus 1:1-6:1" that overlap it.
Lookups work in both directions: the answer is always the other side of the matching row.
"""
import csv
import glob
import os
import re
import sqlite3
from pathlib import Path

from spi import paths

DEFAULT_DB = paths.BUILD_DIR / "links.sqlite"
MAX_V = 999999
MAX_KEY = 9 * 10**18
BATCH = 20000

_REF = re.compile(
    r"^(?P<book>.+?)\s+(?P<a>\d+)(?P<al>[ab]?)(?::(?P<b>\d+))?(?::(?P<c>\d+))?"
    r"(?:\s*-\s*(?P<a2>\d+)(?P<al2>[ab]?)(?::(?P<b2>\d+))?(?::(?P<c2>\d+))?)?$")


def _enc(n: str, letter: str) -> int:
    """Chapter or daf number as an integer; a daf side 'b' sorts after 'a' (2a=4, 2b=5, 3=6)."""
    return int(n) * 2 + (1 if letter == "b" else 0)


def _key(c: int, v: int, s: int) -> int:
    return c * 10**12 + v * 10**6 + s


def parse_ref(ref: str):
    """(book, start_key, end_key) for a ref such as 'Genesis 1:1', 'Berakhot 2a:3' or 'Exodus 1:1-6:1'.

    Returns None when the ref has no numeric part. A ref that stops at a chapter covers every verse in it.
    """
    text = ref.strip().replace("_", " ")
    m = _REF.match(text)
    if not m:
        return None
    book = " ".join(m.group("book").split())
    a, al = m.group("a"), m.group("al")
    b = m.group("b")
    c = m.group("c")
    a2, al2, b2, c2 = m.group("a2"), m.group("al2"), m.group("b2"), m.group("c2")
    if a2 is not None and b is not None and b2 is None:
        # "Genesis 1:1-6" means verses 1 to 6 of chapter 1
        b2, a2, al2 = a2, a, al
    start = _key(_enc(a, al), int(b or 0), int(c or 0))
    if a2 is None:
        if c is not None:
            end = start
        elif b is not None:
            end = _key(_enc(a, al), int(b), MAX_V)
        else:
            end = _key(_enc(a, al) + (0 if al else 1), MAX_V, MAX_V)
        return book, start, end
    c2e = _enc(a2, al2)
    if b2 is not None:
        end = _key(c2e, int(b2), int(c2) if c2 is not None else MAX_V)
    else:
        end = _key(c2e + (0 if al2 else 1), MAX_V, MAX_V)
    return book, start, end


def query_bounds(ref: str):
    """Book and key range for a lookup. A string with no numbers matches the whole book."""
    parsed = parse_ref(ref)
    if parsed is not None:
        return parsed
    return " ".join(ref.strip().replace("_", " ").split()), 0, MAX_KEY


SCHEMA = """
CREATE TABLE links (
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL,
    ref1 TEXT NOT NULL, ref2 TEXT NOT NULL,
    text1 TEXT NOT NULL, text2 TEXT NOT NULL,
    cat1 TEXT NOT NULL, cat2 TEXT NOT NULL
);
CREATE TABLE ends (
    link_id INTEGER NOT NULL,
    side INTEGER NOT NULL,
    book TEXT NOT NULL,
    s_key INTEGER NOT NULL,
    e_key INTEGER NOT NULL
);
"""
INDEXES = "CREATE INDEX ends_book_range ON ends (book, s_key, e_key);\nCREATE INDEX ends_link ON ends (link_id);\n"


def _held_work(text: str, ref: str) -> str:
    return (text or "").strip() or (parse_ref(ref) or (ref.strip(), 0, 0))[0]


def _columns(header: list) -> dict:
    names = [h.strip() for h in header]
    want = {"Citation 1": 0, "Citation 2": 1, "Conection Type": 2, "Text 1": 3, "Text 2": 4,
            "Category 1": 5, "Category 2": 6}
    missing = [k for k in want if k not in names]
    if missing:
        raise ValueError(f"links csv header lacks {missing}: {header}")
    return {want[k]: names.index(k) for k in want}


def build(snapshot_dir, works, out_path=None, report=print) -> dict:
    """Write the links database from every links*.csv in snapshot_dir. Atomic: written beside, then renamed.

    `works` is the set of work titles we hold. A row is kept when at least one side is one of them.
    """
    snapshot_dir = Path(snapshot_dir)
    out_path = Path(out_path) if out_path else DEFAULT_DB
    files = sorted(glob.glob(str(snapshot_dir / "links" / "links[0-9]*.csv")))
    if not files:
        raise FileNotFoundError(f"no links[0-9]*.csv under {snapshot_dir / 'links'}")
    held = set(works)
    tmp = out_path.with_name(out_path.name + ".tmp")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if tmp.exists():
        tmp.unlink()
    stats = {"files": len(files), "rows": 0, "kept": 0, "ends": 0, "book_only_refs": 0}
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        link_rows, end_rows = [], []
        next_id = 1
        for path in files:
            with open(path, newline="", encoding="utf-8") as fh:
                reader = csv.reader(fh)
                cols = _columns(next(reader))
                for row in reader:
                    stats["rows"] += 1
                    if len(row) < 7:
                        continue
                    c1, c2, ctype = row[cols[0]].strip(), row[cols[1]].strip(), row[cols[2]].strip()
                    t1, t2 = row[cols[3]].strip(), row[cols[4]].strip()
                    k1, k2 = row[cols[5]].strip(), row[cols[6]].strip()
                    if not c1 or not c2:
                        continue
                    if not (_held_work(t1, c1) in held or _held_work(t2, c2) in held):
                        continue
                    link_rows.append((next_id, ctype, c1, c2, t1, t2, k1, k2))
                    for side, ref in ((1, c1), (2, c2)):
                        parsed = parse_ref(ref)
                        if parsed is None:
                            # a ref with no numbers (a book or a dictionary entry) covers its whole book
                            stats["book_only_refs"] += 1
                            parsed = query_bounds(ref)
                        end_rows.append((next_id, side, parsed[0], parsed[1], parsed[2]))
                    stats["kept"] += 1
                    next_id += 1
                    if len(link_rows) >= BATCH:
                        con.executemany("INSERT INTO links VALUES (?,?,?,?,?,?,?,?)", link_rows)
                        con.executemany("INSERT INTO ends VALUES (?,?,?,?,?)", end_rows)
                        link_rows, end_rows = [], []
            report(f"{os.path.basename(path)}: kept {stats['kept']} of {stats['rows']} rows so far")
        con.executemany("INSERT INTO links VALUES (?,?,?,?,?,?,?,?)", link_rows)
        con.executemany("INSERT INTO ends VALUES (?,?,?,?,?)", end_rows)
        con.commit()
        con.executescript(INDEXES)
        con.commit()
        stats["ends"] = con.execute("SELECT COUNT(*) FROM ends").fetchone()[0]
    finally:
        con.close()
    os.replace(tmp, out_path)
    report(f"links: files {stats['files']} rows {stats['rows']} kept {stats['kept']} "
           f"ends {stats['ends']} book-only {stats['book_only_refs']} -> {out_path}")
    return stats


def lookup(ref: str, db_path=None, type=None, category=None, limit=0) -> list:
    """Links that touch `ref` (exact, inside it, or overlapping a range), one dict per link.

    Each dict: ref (the other side), matched (the side that matched), type, category, text.
    Order: the narrowest matched citation first, then build order. limit 0 returns every link.
    """
    db_path = Path(db_path) if db_path else DEFAULT_DB
    if not db_path.exists():
        raise FileNotFoundError(f"no links database at {db_path}; run `spi links build`")
    book, lo, hi = query_bounds(ref)
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        sql = ("SELECT CASE e.side WHEN 1 THEN l.ref2 ELSE l.ref1 END, "
               "CASE e.side WHEN 1 THEN l.ref1 ELSE l.ref2 END, l.type, "
               "CASE e.side WHEN 1 THEN l.cat2 ELSE l.cat1 END, "
               "CASE e.side WHEN 1 THEN l.text2 ELSE l.text1 END "
               "FROM ends e JOIN links l ON l.id = e.link_id "
               "WHERE e.book = ? AND e.s_key <= ? AND e.e_key >= ?")
        params = [book, hi, lo]
        if type is not None:
            sql += " AND l.type = ?"
            params.append(type)
        if category is not None:
            sql += (" AND (CASE e.side WHEN 1 THEN l.cat2 ELSE l.cat1 END) = ?")
            params.append(category)
        # narrowest matched citation first (the exact verse before the ranges around it), then build order
        sql += " ORDER BY (e.e_key - e.s_key), l.id, e.side"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = con.execute(sql, params).fetchall()
    finally:
        con.close()
    return [{"ref": r[0], "matched": r[1], "type": r[2], "category": r[3], "text": r[4]} for r in rows]
