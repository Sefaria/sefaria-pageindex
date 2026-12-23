"""Refs by code: a local alias table and a parser for the address that follows a title.

The table (`<build>/refs.sqlite`) is built once from the snapshot's schemas, the toc_index and the scope cards:
Hebrew and English titles of works and of their named parts, common alternates, parashot, and "<commentator> on
<book>". Every ref that is answered is checked against the keyword index, so nothing here can invent a ref.
No network.
"""
import difflib
import gzip
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

from corpus.snapshot import DEFAULT_DEST
from index import links
from index import normalise as nz

DB_NAME = "refs.sqlite"
VERSION = "2"
ROOT_ALIASES = 14          # titles of a work combined with the titles of its named parts

_TOKEN = re.compile("[a-z0-9]+|[א-ת]+")
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")
_APOSTROPHE = re.compile("['’‘`]")

# Names the schemas do not list for an author: alias -> the English name as the cards write it starts with.
_AUTHOR_ALTERNATES = {
    "maimonides": "Moses ben Maimon", "nachmanides": "Moses ben Nachman", "rashba": "Solomon ben Aderet",
    "ritva": "Yom Tov", "maharal": "Judah Loew", "chafetz chaim": "Israel Meir", "חפץ חיים": "Israel Meir",
    "ramchal": "Moshe Chaim Luzzatto", "ibn ezra": "Abraham ibn Ezra", "אבן עזרא": "Abraham ibn Ezra",
}


def key(text: str) -> str:
    """The comparison form of a title: niqqud-free Hebrew and lower-case Latin words, punctuation dropped."""
    t = nz.clean(text or "")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return " ".join(_TOKEN.findall(_APOSTROPHE.sub("", t).lower().translate(_FINALS)))


def snapshot_dir() -> Path:
    return Path(os.environ.get("SPI_SNAPSHOT_DIR") or DEFAULT_DEST)


# ---------------------------------------------------------------- building the table

def _titles(node: dict) -> list:
    """(lang, text, primary) of a schema node."""
    return [(t.get("lang"), t.get("text", ""), bool(t.get("primary"))) for t in node.get("titles") or []
            if t.get("text")]


def _root_titles(schema: dict) -> list:
    """(text, rank) of a work: its two primary titles first, then the variants."""
    out = [(schema.get("title", ""), 0), (schema.get("heTitle", ""), 0)]
    out += [(t, 0 if primary else 1) for _, t, primary in _titles(schema.get("schema") or {})]
    out += [(t, 1) for t in (schema.get("titleVariants") or []) + (schema.get("heTitleVariants") or [])]
    seen = {}
    for text, rank in out:
        k = key(text)
        if k and (k not in seen or rank < seen[k][1]):
            seen[k] = (text, rank)
    return sorted(seen.values(), key=lambda x: x[1])


def _is_talmud(node: dict) -> bool:
    return (node.get("addressTypes") or [""])[0] == "Talmud"


def _work_aliases(schema: dict):
    """(alias text, canonical ref, talmud, rank) of a work and of its named parts."""
    work = schema["title"]
    roots = _root_titles(schema)
    tree = schema.get("schema") or {}
    for text, rank in roots:
        yield text, work, _is_talmud(tree), rank

    def walk(node, canon, prefixes):
        for child in node.get("nodes") or []:
            if child.get("default"):
                yield from walk(child, canon, prefixes)
                continue
            titles = _titles(child)
            primary = next((t for lang, t, p in titles if p and lang == "en"), child.get("title") or "")
            if not primary:
                continue
            name = f"{canon}, {primary}"
            he = next((t for lang, t, p in titles if p and lang == "he"), "")
            talmud = _is_talmud(child)
            for text in {t for _, t, _ in titles} | {primary}:
                for prefix in prefixes:
                    yield f"{prefix} {text}", name, talmud, 1
                if len(key(text).split()) > 1:          # a distinctive part name may stand alone
                    yield text, name, talmud, 3
            yield from walk(child, name, [f"{p} {t}" for p in prefixes[:4] for t in (primary, he) if t])

    yield from walk(tree, work, [t for t, _ in roots[:ROOT_ALIASES]])


def _alt_aliases(schema: dict):
    """(alias, ref, talmud, rank) of named alternate divisions (parashot and the like)."""
    for name, alt in (schema.get("alts") or {}).items():
        if name not in ("Parasha", "Parashah"):
            continue
        for node in alt.get("nodes") or []:
            ref = node.get("wholeRef")
            if not ref:
                continue
            for lang, text, _ in _titles(node):
                prefix = "פרשת" if lang == "he" else "Parashat"
                if key(text).startswith((key("פרשת"), "parashat")):
                    yield text, ref, False, 1
                else:
                    yield f"{prefix} {text}", ref, False, 1


def _author_names(a: dict) -> list:
    out = [a.get("he", "")]
    en = a.get("en", "")
    m = re.match(r"^(.*?)\s*\((.*)\)\s*$", en)
    out += [en] + ([m.group(1), m.group(2)] if m else [])
    return [n for n in out if n]


def build(db_path, snapshot, cards, data_dir=None, report=lambda m: None) -> int:
    """Write the alias table (atomically) for the works that have a card. Returns the number of aliases."""
    db_path, snapshot = Path(db_path), Path(snapshot)
    order = {slug: i for i, slug in enumerate(cards.works)}
    schemas = {}
    for path in sorted((snapshot / "schemas").glob("*.json")):
        try:
            s = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        slug = cards.by_title.get(s.get("title"))
        if slug:
            schemas[s["title"]] = (slug, s)
    aliases, authors = [], {}
    for title, (slug, s) in schemas.items():
        o = order[slug]
        for text, ref, talmud, rank in _work_aliases(s):
            aliases.append((key(text), ref, slug, int(talmud), rank, o))
        for text, ref, talmud, rank in _alt_aliases(s):
            aliases.append((key(text), ref, slug, int(talmud), rank, o))
        for a in (s.get("authors") or []) + ([s["collective_title"]] if s.get("collective_title") else []):
            name = cards.works[slug].get("author") or (s.get("collective_title") or {}).get("en") or ""
            if not name:
                continue
            for alias in _author_names(a):
                authors.setdefault((key(alias), name), None)
        # "<commentator> on <book>" in every spelling of the book
        bases = s.get("base_text_titles") or []
        names = s.get("collective_title")
        if names and len(bases) == 1:
            base = bases[0]["en"] if isinstance(bases[0], dict) else bases[0]
            if base in schemas:
                talmud = _is_talmud(s.get("schema") or {})
                for text, rank in _root_titles(schemas[base][1])[:40]:
                    he = bool(re.search("[א-ת]", text))
                    who = names.get("he" if he else "en", "")
                    if who:
                        for alias in (f"{who} {'על' if he else 'on'} {text}", f"{who} {text}"):
                            aliases.append((key(alias), title, slug, int(talmud), 1, o))
    # works without a schema file are still found by their card titles
    for slug, c in cards.works.items():
        if c["en_title"] not in schemas:
            for text in (c["en_title"], c.get("he_title", "")):
                aliases.append((key(text), c["en_title"], slug, 0, 0, order[slug]))
    for alias, start in _AUTHOR_ALTERNATES.items():
        for _, name in list(authors):
            if name.startswith(start):
                authors.setdefault((key(alias), name), None)
    # named sections listed in the toc_index
    seen_toc = set()
    for path in sorted(Path(data_dir or "", "seed", "toc_index").glob("*.json.gz")) if data_dir else []:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            shelf = json.load(f)
        for book in shelf.get("books", []):
            for e in book.get("entries", []):
                if len(e) < 6 or not e[3] or not e[5] or not e[3][0].isascii() or e[3][-1].isdigit() or (e[3], e[5]) in seen_toc:
                    continue
                seen_toc.add((e[3], e[5]))
                k = key(e[5])
                if len(k.split()) > 1:
                    aliases.append((k, e[3], "", 0, 4, len(order)))
    tmp = db_path.with_name(f"{db_path.name}.{os.getpid()}.tmp")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(
            "CREATE TABLE alias (key TEXT, ref TEXT, work TEXT, talmud INT, rank INT, ord INT);"
            "CREATE TABLE author (key TEXT, name TEXT); CREATE TABLE meta (stamp TEXT);")
        con.executemany("INSERT INTO alias VALUES (?,?,?,?,?,?)", [a for a in aliases if a[0]])
        con.executemany("INSERT INTO author VALUES (?,?)", [a for a in authors if a[0]])
        con.executescript("CREATE INDEX alias_key ON alias (key); CREATE INDEX author_key ON author (key);")
        con.execute("INSERT INTO meta VALUES (?)", (_stamp(snapshot, data_dir),))
        con.commit()
    finally:
        con.close()
    os.replace(tmp, db_path)
    report(f"refs: {len(schemas)} schemas, {len(aliases)} aliases -> {db_path}")
    return len(aliases)


def _stamp(snapshot, data_dir) -> str:
    """Changes when the snapshot or the scope cards do, so a stale table is rebuilt."""
    parts = [VERSION, str(snapshot), str(data_dir)]
    for p in (Path(snapshot, "schemas"), Path(data_dir or "", "cards.jsonl")):
        try:
            st = p.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("-")
    return "|".join(parts)


# ---------------------------------------------------------------- the address after a title

_WORDS = {key(w) for w in (
    "chapter verse daf page siman seif perek pasuk halakhah halakha halacha halachah mishnah mishna section "
    "paragraph comment ch v פרק פסוק דף סימן סעיף הלכה משנה אות פסקה").split()}
_GEMATRIA = dict(zip("אבגדהוזחטיכלמנסעפצקרשת",
                     [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 200, 300, 400]))
_HE_FINAL = str.maketrans("ךםןףץ", "כמנפצ")


def gematria(word: str):
    """The number written by a Hebrew numeral (ב, טו, רנג), or None when the word is not one."""
    letters = word.translate(_HE_FINAL)
    if not 1 <= len(letters) <= 4 or any(c not in _GEMATRIA for c in letters):
        return None
    values = [_GEMATRIA[c] for c in letters]
    if len(values) > 1 and letters[-2:] not in ("טו", "טז") and any(a <= b and a != 400 for a, b in zip(values, values[1:])):
        return None
    return sum(values)


def _numeral(token: str) -> str:
    """An address word without niqqud, invisible marks, geresh or gershayim. Not nz.clean: that reads ה׳ and ד׳ as
    the divine name, and here they are the numbers 5 and 4."""
    marked = unicodedata.normalize("NFKD", token)
    return "".join(c for c in marked if c not in "'\"׳״”“‘’" and not unicodedata.combining(c)
                   and unicodedata.category(c) != "Cf")


def _components(text: str, talmud: bool):
    """The numbers of one address: ['2a', '3'] or ['1', '1']. None when a word is not part of an address."""
    text = text.strip(" ,;")
    if talmud:
        # ע״א after a daf is its first side; standing where the daf is named it is the number 71
        text = re.sub(r"(?<=\S)(?<!^דף)\s+(?:ע[\"״”']{1,2}|עמוד\s+)([אב])(?![א-ת])", lambda m: " amud" + m[1], text)
        text = re.sub(r"\bamud\s+([ab])\b", lambda m: " amud" + {"a": "א", "b": "ב"}[m[1]], text, flags=re.I)
        # "ב." is daf 2 amud a and "ב:" is daf 2 amud b
        text = re.sub(r"^((?:דף\s+)?[א-ת]{1,3}['׳\"״]?[א-ת]?)([.:])$",
                      lambda m: f"{m[1]} amud{'א' if m[2] == '.' else 'ב'}", text)
    out, amud_done = [], False
    for tok in re.split(r"[\s:.,]+", text):
        if not tok:
            continue
        if tok.startswith("amud") and tok[4:] in ("א", "ב") and len(out) == 1 and not amud_done:
            out[0] = out[0].rstrip("ab") + ("a" if tok[4:] == "א" else "b")
            amud_done = True
            continue
        bare = _numeral(tok)
        if key(bare) in _WORDS:
            continue
        if re.fullmatch(r"\d+[ab]?", bare, re.I):
            out.append(bare.lower())
            continue
        thousands = re.fullmatch("([א-ט])['׳]([א-ת].*)", tok)          # א׳קס״ח is 1168
        n = gematria(bare[1:] if thousands else bare)
        if thousands and n is not None:
            n += 1000 * _GEMATRIA[thousands[1]]
        if n is None:
            return None
        if talmud and len(out) == 1 and not amud_done and n in (1, 2):      # he_ref style: ב׳ א:ג׳
            out[0] += "a" if n == 1 else "b"
            amud_done = True
            continue
        out.append(str(n))
    return out


def parse_address(rest: str, talmud: bool):
    """(start components, end components or []) of what follows a title; None when it is not an address."""
    sides = re.split(r"\s*[-–—]\s*|\s+עד\s+", rest.strip())
    if len(sides) > 2:
        return None
    start = _components(sides[0], talmud)
    if start is None or len(start) > 4:
        return None
    if len(sides) == 1:
        return start, []
    end = _components(sides[1], talmud)
    if not end or not start or len(end) > 4:
        return None
    if talmud and end in (["a"], ["b"]):
        end = [start[0].rstrip("ab") + end[0]]
    if len(end) < len(start):
        end = start[:len(start) - len(end)] + end
    return start, end


# ---------------------------------------------------------------- resolving

class Refs:
    def __init__(self, library, db_path=None, snapshot=None, report=lambda m: None):
        self.lib = library
        self.db_path = Path(db_path or library.build / DB_NAME)
        self.snapshot = Path(snapshot or snapshot_dir())
        self.lock = threading.Lock()
        self._con = None
        self._primary_titles = None
        self.ensure(report)

    def ensure(self, report=lambda m: None) -> None:
        stamp = _stamp(self.snapshot, self.lib.data)
        try:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
            current = con.execute("SELECT stamp FROM meta").fetchone()[0]
            con.close()
        except (sqlite3.Error, TypeError):
            current = None
        if current != stamp:
            started = time.time()
            build(self.db_path, self.snapshot, self.lib.cards, self.lib.data, report)
            report(f"refs: built in {time.time() - started:.1f}s")
        self._con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False)

    def _query(self, sql, args=()):
        with self.lock:
            return self._con.execute(sql, args).fetchall()

    def titles(self, alias_key: str) -> list:
        """[(canonical ref, work slug, talmud, rank)] of an alias, best first."""
        rows = self._query("SELECT ref, work, talmud, rank FROM alias WHERE key = ? ORDER BY rank, ord, ref LIMIT 40",
                           (alias_key,))
        best = {}
        for r in rows:
            best.setdefault(r[0], r)          # the best-ranked row of each ref
        return list(best.values())

    def authors(self, alias_key: str) -> list:
        return [r[0] for r in self._query("SELECT DISTINCT name FROM author WHERE key = ? ORDER BY name LIMIT 12",
                                          (alias_key,))]

    # -------------------------------------------------- one string that should be a ref

    def _splits(self, q: str):
        """(title part, address part) candidates, longest title first."""
        words = re.split(r"(\s+|,\s*)", q)
        for i in range(len(words), 0, -2):
            title, rest = "".join(words[:i]), "".join(words[i:])
            yield title.strip(" ,"), rest.strip(" ,")
        # an address written against the title: "ברכות ב." keeps its mark in `rest` above

    def _exists(self, ref: str):
        docs = self.lib.locate(ref)
        return docs[0] if docs else None

    def _answer(self, start: dict, end: dict = None, whole: str = "") -> dict:
        ref, he = start["ref"], start["he_ref"]
        if end and whole and ref.startswith(whole + ":"):              # a section made of its passages
            return {"ref": whole, "he_ref": he.rsplit(":", 1)[0], "scope": start["scope"], "work": start["work"],
                    "type": "section", "start": ref, "end": end["ref"]}
        kind = "segment" if start["kind"] == "leaf" else "section"
        out = {"ref": ref, "he_ref": he, "scope": start["scope"], "work": start["work"], "type": kind,
               "start": ref, "end": ""}
        if end and end["ref"] != ref:
            out.update(ref=whole or f"{ref}-{end['ref']}", he_ref=f"{he}-{end['he_ref']}", type="range",
                       end=end["ref"])
        return out

    def _build_ref(self, canon: str, work: str, talmud: bool, rest: str):
        """The answer for a title and an address, or the first ref that was tried and does not exist."""
        parsed = parse_address(rest, talmud)
        if parsed is None:
            return None, ""
        start, end = parsed
        if ":" in canon or re.search(r"\d[-–]\d", canon):          # an alias that already names a range
            if start:
                return None, ""
            a, b = _split(canon)
            x, y = self._exists(a), self._exists(b)
            if x and y:
                return self._answer(x, y, canon), ""
            cut = self._cut(work, a, b, canon)
            return (cut, "") if cut else (None, canon)
        if not start:
            found = self._exists(canon)
            if found:
                return self._answer(found), ""
            card = self.lib.cards.works.get(work)
            if card and card["en_title"] == canon:          # a work split into several scopes has no root ref
                return {"ref": canon, "he_ref": card.get("he_title", ""), "work": work, "type": "work",
                        "scopes": self.lib.cards.primary(work)[:40], "start": "", "end": ""}, ""
            return None, canon
        sep = " "
        first = f"{canon}{sep}{':'.join(start)}"
        daf_only = talmud and len(start) == 1 and start[0].isdigit()
        if daf_only:
            start = [start[0] + "a"]
            end = end or [start[0][:-1] + "b"]
            first = f"{canon} {start[0]}"
        if end and talmud and len(end) == 1 and end[0].isdigit():
            end = [end[0] + "b"]
        a = self._exists(first)
        if not end:
            if a:
                return self._answer(a), ""
            span = self._section(first, work)
            if span:
                return self._answer(*span, first), ""
            return None, first
        last = f"{canon} {':'.join(end)}"
        asked = f"{first}-{':'.join(end)}"
        if not a:
            span = self._section(first, work)
            if not span:
                cut = self._cut(work, first, last, asked)
                return (cut, "") if cut else (None, first)
            a = span[0]
        b = self._exists(last)
        if not b:
            span = self._section(last, work)
            b = span[1] if span else None
        if not b and daf_only:
            return self._answer(a), ""
        if not b:
            cut = self._cut(work, first, last, asked)
            return (cut, "") if cut else (None, last)
        common = 0
        while common < len(start) - 1 and common < len(end) - 1 and start[common] == end[common]:
            common += 1
        whole = f"{first}-{':'.join(end[common:])}" if len(start) == len(end) else f"{first}-{':'.join(end)}"
        return self._answer(a, b, whole), ""

    def _cut(self, work: str, first: str, last: str, asked: str):
        """The answer for a range with an end that holds no passage (a commentary has no comment on every verse or
        line): cut to the first and last passages inside it, or None when there is none."""
        cut = self.lib.clip(work, first, last)
        if not cut:
            return None
        x, y = self._exists(cut[0]), self._exists(cut[1])
        if not x or not y:
            return None
        return dict(self._answer(x, y, join_range(*cut)), cut_from=asked)

    def _section(self, ref: str, work: str):
        """The first and last passage of a numbered section that has no node of its own (a daf of a tractate that
        is split by perek), or None."""
        prefix = '{"ref": ' + json.dumps(ref + ":", ensure_ascii=False)[:-1]
        ranged = re.compile(re.escape(prefix) + r'\d+-[^"]*"')          # an amud node named by its range
        first = last = None
        for slug in self.lib.cards.primary(work):
            with open(self.lib.data / "scopes" / f"{slug}.sidecar.jsonl", encoding="utf-8") as f:
                for line in f:
                    if line.startswith(prefix) and not ranged.match(line):
                        first = first or line
                        last = line
        if first is None:
            return None
        a, b = (self._exists(json.loads(x)["ref"]) for x in (first, last))
        if not a or not b:
            return None
        a = dict(a, kind="node")
        return a, b

    def resolve(self, q: str, near: bool = True) -> dict:
        """`near` False leaves the nearest refs out of a not_found answer: looking for them is slow."""
        q = " ".join((q or "").replace("_", " ").split())
        found = self._exists(q) if q else None          # before the cut: some real refs are very long
        if found:
            return self._answer(found)
        q = q[:300]
        inner = re.search(r"\(([^()]*\d[^()]*[-–][^()]+)\)$", q)          # "Aliyah 1 (Genesis 6:9-6:22)"
        if inner:
            answer = self.resolve(inner.group(1), near)
            if not answer.get("not_found"):
                return answer
        missing = None
        splits = [(key(t), rest) for t, rest in self._splits(q)]
        found = [(k, rest, self.titles(k)[:8]) for k, rest in splits if k]
        # a work's own titles and common names win over a part name standing alone, however long it is
        for weak in (False, True):
            for k, rest, titles in found:
                for canon, work, talmud, rank in titles:
                    if (rank > 2) != weak:
                        continue
                    answer, tried = self._build_ref(canon, work, bool(talmud), rest)
                    if answer:
                        return answer
                    if tried and missing is None:
                        missing = (tried, canon, work)
                if missing:
                    break
            if missing:
                break
        out = {"not_found": True, "query": q}
        if not near:
            return out
        if missing:
            out["tried"] = missing[0]
            out["nearest"] = self.nearest(*missing)
        else:
            out["nearest"] = self.suggest(q)
        return out

    def nearest(self, tried: str, canon: str, work: str) -> list:
        """Real refs closest to one that does not exist: the last before it and the first after it."""
        want = links.parse_ref(tried)
        below, above = {}, {}
        for slug in self.lib.cards.primary(work):
            path = self.lib.data / "scopes" / f"{slug}.sidecar.jsonl"
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = re.match(r'\{"ref": "((?:[^"\\]|\\.)*)"', line)
                    if not m:
                        continue
                    ref = json.loads(f'"{m.group(1)}"')
                    if not ref.startswith(canon) or '"amud": true' in line:
                        continue
                    p = links.parse_ref(ref)
                    if not (want and p and p[0] == want[0]):
                        continue
                    depth = ref.count(":")
                    side = below if p[1] <= want[1] else above
                    best = side.get(depth)
                    if best is None or (p[1] > best[0] if side is below else p[1] < best[0]):
                        side[depth] = (p[1], ref)
        picks = [side[d][1] for side in (below, above) for d in sorted(side)]
        if not picks:
            card = self.lib.cards.works.get(work, {})
            rng = card.get("ref_range") or {}
            picks = [r for r in (canon, rng.get("first"), rng.get("last")) if r]
        out = []
        for ref in dict.fromkeys(picks):
            doc = self._exists(ref)
            if doc:
                out.append({"ref": ref, "he_ref": doc["he_ref"], "scope": doc["scope"]})
        return out[:4]

    def suggest(self, q: str) -> list:
        """Works whose title looks like the input."""
        if self._primary_titles is None:
            titles = {}
            for slug, c in self.lib.cards.works.items():
                for t in (c["en_title"], c.get("he_title", "")):
                    titles.setdefault(key(t), slug)
            self._primary_titles = titles          # assigned whole: requests run on several threads
        words = key(re.sub(r"[\d:]+[ab]?", " ", q))
        out = []
        for k in difflib.get_close_matches(words, self._primary_titles, n=4, cutoff=0.6):
            c = self.lib.cards.works[self._primary_titles[k]]
            out.append({"ref": c["en_title"], "he_ref": c.get("he_title", ""), "work": c["slug"]})
        return out

    # -------------------------------------------------- titles, refs and authors inside a question

    def mentions(self, q: str) -> list:
        """What a query names, longest match first and without overlaps: [{type: ref|work|author, ...}]."""
        words = [w for w in re.split(r"\s+", " ".join((q or "").split())[:400]) if w]
        out, i = [], 0
        while i < len(words):
            step = 1
            for n in range(min(9, len(words) - i), 0, -1):
                title = " ".join(words[i:i + n]).strip(" ,.?!;()")
                k = key(title)
                if not k or len(k) < 3:
                    continue
                found = self.titles(k)
                names = self.authors(k)
                bare = k[1:] if len(k) > 3 and k[0] in "בומלשה" else ""          # ו, ב, ה ... before the name
                if not names and bare:
                    names = self.authors(bare)
                if n == 1:          # one ordinary word is a title only when it is a work's own title
                    found = [f for f in found if f[3] == 0]
                if not found and bare and n > 1:
                    found = [f for f in self.titles(bare) if f[3] <= 3]
                if not found and not names:
                    continue
                if found:
                    canon, work, talmud, rank = found[0]
                    hit, used = self._address_after(canon, work, bool(talmud), words[i + n:])
                    if hit:
                        out.append(dict(hit, type="ref", matched=" ".join(words[i:i + n + used])))
                        step = n + used
                    else:
                        out.append({"type": "work", "ref": canon, "work": work, "matched": title, "rank": rank,
                                    "works": [f[1] for f in found[:4] if f[1]]})
                        step = n
                if names:
                    out.append({"type": "author", "names": names, "matched": title})
                    step = max(step, n)
                break
            i += step
        return out

    def _address_after(self, canon, work, talmud, words):
        """The longest run of the following words that is an address of an existing passage."""
        for n in range(min(6, len(words)), 0, -1):
            rest = " ".join(words[:n]).rstrip(" ,?!;()")
            if not re.search("[0-9א-ת]", rest):
                continue
            parsed = parse_address(rest, talmud)
            if not parsed or not parsed[0]:
                continue
            # one Hebrew letter or short word alone is too weak to be read as a number
            if len(words[:n]) == 1 and not re.search(r"[0-9'׳\"״:.]", rest):
                continue
            answer, _ = self._build_ref(canon, work, talmud, rest)
            if answer and answer.get("start"):
                return answer, n
        return None, 0


def join_range(first: str, last: str) -> str:
    """'Book 2a:1:1-7a:12:1' from the two refs of one book."""
    if first == last:
        return first
    book, _, a = first.rpartition(" ")
    a, b = a.split(":"), last.rpartition(" ")[2].split(":")
    common = 0
    while common < min(len(a), len(b)) - 1 and a[common] == b[common]:
        common += 1
    return f"{book} {':'.join(a)}-{':'.join(b[common:] if len(a) == len(b) else b)}"


def _split(canon: str) -> tuple:
    from search.library import split_range
    a, b = split_range(canon)
    return (a, b) if a else (canon, canon)
