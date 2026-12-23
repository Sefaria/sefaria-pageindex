"""Read access to the library: cards, the keyword index, and the scope files, loaded on demand.

Nothing is loaded at start but the scope cards (trimmed). A sidecar, a tree's notes or a markdown line range is read
when asked for and kept in a small cache bounded by count and bytes. Every cached value carries the file's mtime and
size, so a tree rewritten by the summary job is picked up on the next request.
"""
import bisect
import collections
import itertools
import json
import os
import re
import threading
from pathlib import Path

import tantivy

from corpus.split import count_tokens, encoder, est_text_tokens
from index import keyword as kw
from index import links
from spi.paths import BUILD_DIR, DATA_DIR

CACHE_ENTRIES = 24
CACHE_BYTES = 32 * 1024 * 1024       # of file bytes; parsed rows take about three times that
PART_TOKENS = 8000
PAGE_CACHE = 512                     # remembered page boundaries of get_structure

_HEBREW = re.compile("[\u0590-\u05ff]+")
_SENTENCE = re.compile(r"(?<=[.!?׃:])\s+")
_REF_LIST_NODE = re.compile(r"\((?P<range>[^()]+?[-–][^()]+)\)$")
_NUMBERED = re.compile(r"^(?P<book>.+?) (?P<at>\d+[ab]?(?::\d+)*)$")


def position(ref: str):
    """(book, numbers) of a numbered ref of any depth, comparable in document order; daf side b follows a."""
    m = _NUMBERED.match(ref)
    if not m:
        return None
    head, *rest = m["at"].split(":")
    return m["book"], (int(head.rstrip("ab")) * 2 + head.endswith("b"), *map(int, rest))


def tokens(text: str) -> int:
    """Estimated tokens of mixed Hebrew and English text, from the ratios measured for this corpus."""
    he = "".join(_HEBREW.findall(text))
    return int(est_text_tokens(he, _HEBREW.sub("", text))) + 1


class NotFound(LookupError):
    """A scope, node, ref or category that the library does not hold."""


class FileCache:
    def __init__(self, max_entries=CACHE_ENTRIES, max_bytes=CACHE_BYTES):
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.items = collections.OrderedDict()      # (kind, path) -> (stamp, value, bytes)
        self.bytes = 0
        self.lock = threading.RLock()

    def get(self, kind: str, path: Path, load):
        stat = os.stat(path)
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        key = (kind, str(path))
        with self.lock:
            hit = self.items.get(key)
            if hit and hit[0] == stamp:
                self.items.move_to_end(key)
                return hit[1]
        value = load(path)
        with self.lock:
            if key in self.items:
                self.bytes -= self.items.pop(key)[2]
            self.items[key] = (stamp, value, stat.st_size)
            self.bytes += stat.st_size
            while self.items and (len(self.items) > self.max_entries or self.bytes > self.max_bytes):
                self.bytes -= self.items.popitem(last=False)[1][2]
        return value


class Rows:
    """One scope's sidecar: rows in document order, the row of a ref, and each row's parent and children."""

    def __init__(self, path: Path):
        keep = ("ref", "he_ref", "level", "line_start", "line_end", "leaf", "tok_est")
        self.rows, self.by_ref, self.parent, self.children = [], {}, [], []
        stack = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                full = json.loads(line)
                row = {k: full.get(k, "") for k in keep}
                i = len(self.rows)
                while stack and self.rows[stack[-1]]["level"] >= row["level"]:
                    stack.pop()
                self.parent.append(stack[-1] if stack else None)
                self.children.append([])
                if stack:
                    self.children[stack[-1]].append(i)
                stack.append(i)
                self.rows.append(row)
                self.by_ref.setdefault(row["ref"], i)


def _card_fields(card: dict) -> dict:
    keep = ("id", "level", "slug", "work", "en_title", "he_title", "category_path", "corpus", "author", "author_he",
            "description", "layout", "nodes", "segments", "scopes", "ref_range", "tokens")
    return {k: card[k] for k in keep if k in card}


class Cards:
    def __init__(self, path: Path):
        self.works, self.scopes, self.groups = {}, {}, {}
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                c = _card_fields(json.loads(line))
                if c["level"] == "work":
                    self.works[c["slug"]] = c
                elif c["level"] == "sub-scope":
                    self.scopes[c["slug"]] = c
                else:
                    self.groups[c["id"]] = c
        self.by_title = {c["en_title"]: slug for slug, c in self.works.items()}
        self.work_scopes = collections.defaultdict(list)
        for slug, c in self.scopes.items():
            c["work_slug"] = c["work"].split(":", 1)[1]
            self.work_scopes[c["work_slug"]].append(slug)

    def primary(self, work: str) -> list:
        """The scopes that hold the work's text once: the default layout, else by-perek."""
        slugs = self.work_scopes.get(work, [])
        for layout in ("default", "by-perek"):
            chosen = [s for s in slugs if self.scopes[s].get("layout", "default") == layout]
            if chosen:
                return chosen
        return slugs

    def merged(self, slug: str) -> str:
        """A by-perek scope that has a default twin stands for that twin."""
        card = self.scopes.get(slug)
        if not card or card.get("layout") != "by-perek":
            return slug
        primary = self.primary(card["work_slug"])
        if slug in primary:
            return slug
        twin = slug.replace("-by-perek", "")
        return twin if twin in self.scopes else primary[0]


class Library:
    def __init__(self, data_dir=None, build_dir=None):
        self.data = Path(data_dir or DATA_DIR).resolve()
        self.build = Path(build_dir or BUILD_DIR)
        self.cache = FileCache()
        self.cards_cache = FileCache(max_entries=1, max_bytes=1 << 40)     # held for the whole run
        self._searcher = (None, None)
        self._pages = collections.OrderedDict()      # (sidecar, node, query) -> (stamp, children per page)
        self.lock = threading.RLock()

    # ------------------------------------------------------------ cards and index

    @property
    def cards(self) -> Cards:
        return self.cards_cache.get("cards", self.data / "cards.jsonl", Cards)

    @property
    def searcher(self) -> kw.Searcher:
        path = kw.index_path(self.build).resolve()
        try:
            stamp = (str(path), os.stat(path / "meta.json").st_mtime_ns)
        except OSError:
            raise FileNotFoundError(f"no keyword index at {path}; run `spi kw build`") from None
        with self.lock:
            if self._searcher[0] != stamp:
                self._searcher = (stamp, kw.Searcher(self.build))
            return self._searcher[1]

    def locate(self, ref: str) -> list:
        """Index documents whose ref is exactly `ref`: [{ref, he_ref, scope, work, kind}]."""
        s = self.searcher
        hits = s.searcher.search(tantivy.Query.term_query(s.schema, "ref", ref), limit=8, count=False).hits
        out = []
        for _, address in hits:
            d = s.searcher.doc(address).to_dict()
            doc = {k: (d.get(k) or [""])[0] for k in ("ref", "he_ref", "scope", "work", "kind")}
            if doc["kind"] != "card":
                out.append(doc)
        return out

    # ------------------------------------------------------------ scope files

    def scope_card(self, slug: str) -> dict:
        """The card of a known scope. Every file name is built from a known slug, never from raw input."""
        card = self.cards.scopes.get(slug or "")
        if card is None:
            raise NotFound(f"no scope {slug!r}")
        return card

    def _path(self, slug: str, suffix: str) -> Path:
        self.scope_card(slug)
        return self.data / "scopes" / f"{slug}{suffix}"

    def rows(self, slug: str) -> Rows:
        return self.cache.get("rows", self._path(slug, ".sidecar.jsonl"), Rows)

    def notes(self, slug: str) -> dict:
        """{ref: (summary, note)} from the scope's tree file."""
        path = self._path(slug, ".tree.json")
        if not path.exists():
            return {}
        scope = {"file": f"{slug}.md"}
        return self.cache.get("notes", path, lambda _: kw.tree_notes(self.data, scope))

    def lines(self, slug: str, first: int, last: int) -> list:
        """Lines `first`..`last` (1-based, inclusive) of the scope's markdown."""
        with open(self._path(slug, ".md"), encoding="utf-8") as f:
            return [x.rstrip("\n") for x in itertools.islice(f, first - 1, last)]

    def _page_stamp(self, slug: str) -> tuple:
        """Changes when the scope's files or the keyword index do, and with them a page's labels and matches."""
        out = [self.searcher and self._searcher[0]]
        for suffix in (".sidecar.jsonl", ".tree.json", ".md"):
            try:
                st = os.stat(self._path(slug, suffix))
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def page_sizes(self, key: tuple, slug: str):
        stamp = self._page_stamp(slug)
        with self.lock:
            hit = self._pages.get(key)
            if hit and hit[0] == stamp:
                self._pages.move_to_end(key)
                return hit[1]
        return None

    def keep_page_sizes(self, key: tuple, slug: str, sizes: list) -> None:
        stamp = self._page_stamp(slug)
        with self.lock:
            self._pages[key] = (stamp, sizes)
            while len(self._pages) > PAGE_CACHE:
                self._pages.popitem(last=False)

    # ------------------------------------------------------------ passages

    def _place(self, ref: str):
        """(scope, row index) of a ref, preferring the work's primary layout."""
        for doc in self.locate(ref):
            slug = doc["scope"]
            i = self.rows(slug).by_ref.get(ref)
            if i is not None:
                return slug, i
        raise NotFound(f"no passage {ref!r}")

    def clip(self, work: str, first: str, last: str):
        """(first, last) passages of the work inside `first`..`last`, neither of which needs to exist; None when the
        range holds none."""
        lo, hi = position(first), position(last)
        # an alternate layout may name "Rif Taanit" for the passages of "Rif Ta'anit"
        book = lo[0].replace("'", "") if lo else ""
        if not lo or not hi or hi[0].replace("'", "") != book:
            return None
        found = []
        for slug in self.cards.primary(work):
            for row in self.rows(slug).rows:
                at = position(row["ref"]) if row["leaf"] else None
                # "7a" as the end covers every passage of 7a, so only that many numbers are compared
                if at and at[0].replace("'", "") == book and at[1] >= lo[1] and at[1][:len(hi[1])] <= hi[1]:
                    found = [found[0] if found else row["ref"], row["ref"]]
        return tuple(found) or None

    def passage_lines(self, start: str, end: str = "") -> tuple:
        """(scope, he_ref, markdown lines) of one ref, or of the passage from `start` to `end`."""
        inner = _REF_LIST_NODE.search(start)
        slug, i = self._place(start)
        card = self.scope_card(slug)
        if inner and not end and slug not in self.cards.primary(card["work_slug"]):
            a, b = split_range(inner.group("range"))
            if a:
                if not self.locate(a) or not self.locate(b):          # no comment on an end of the perek
                    cut = self.clip(card["work_slug"], a, b)
                    if not cut:
                        raise NotFound(f"{card['en_title']} has no passage between {a!r} and {b!r}")
                    a, b = cut
                return self.passage_lines(a, b)
        row = self.rows(slug).rows[i]
        if not end or end == start:
            body = self.lines(slug, row["line_start"], row["line_end"])
            return slug, row["he_ref"], body[1:] if row["leaf"] else body
        end_slug, j = self._place(end)
        last = self.rows(end_slug).rows[j]
        if end_slug == slug:
            return slug, row["he_ref"], self.lines(slug, row["line_start"], last["line_end"])
        order = self.cards.primary(card["work_slug"])
        if slug not in order or end_slug not in order or order.index(end_slug) < order.index(slug):
            raise NotFound(f"{start!r} to {end!r} is not one passage")
        body = []
        for s in order[order.index(slug):order.index(end_slug) + 1]:
            rows = self.rows(s).rows
            first = row["line_start"] if s == slug else rows[1 if len(rows) > 1 else 0]["line_start"]
            body += self.lines(s, first, last["line_end"] if s == end_slug else rows[0]["line_end"])
        return slug, row["he_ref"], body

    def content(self, start: str, end: str = "", part: int = 1) -> dict:
        slug, he_ref, body = self.passage_lines(start, end)
        parts = split_parts(body)
        if not 1 <= part <= len(parts):
            raise NotFound(f"part {part} of {len(parts)} does not exist")
        # a whole passage is trimmed; numbered parts are not, so that joined they are the passage
        text = parts[0].strip() if len(parts) == 1 else parts[part - 1]
        out = {"he_ref": he_ref, "scope": slug, "text": text}
        if len(parts) > 1:
            out.update(part=part, parts=len(parts),
                       note=f"This passage is long: part {part} of {len(parts)}. Ask for part=2 and on for the rest.")
        return out


def split_range(text: str) -> tuple:
    """('Genesis 1:1', 'Genesis 2:3') from 'Genesis 1:1-2:3'; ('', '') when it is not a numeric range."""
    m = re.match(r"^(?P<book>.+?) (?P<a>\d+[ab]?(?::\d+)*)\s*[-–]\s*(?P<b>\d+[ab]?(?::\d+)*)$", text.strip())
    if not m:
        return "", ""
    a, b = m["a"].split(":"), m["b"].split(":")
    if len(b) < len(a):
        b = a[:len(a) - len(b)] + b
    return f"{m['book']} {':'.join(a)}", f"{m['book']} {':'.join(b)}"


def _cut_word(word: str, limit: int):
    """A single word over the limit, cut between o200k tokens. The cuts are offsets into the word, so the pieces
    join back to it exactly."""
    bounds = sorted({*encoder().decode_with_offsets(encoder().encode_ordinary(word))[1], len(word)} - {0})
    start = 0
    while start < len(word):
        low, high = bisect.bisect_right(bounds, start), len(bounds)
        while low < high:                              # the last boundary whose piece still fits
            mid = (low + high) // 2
            if tokens(word[start:bounds[mid]]) <= limit:
                low = mid + 1
            else:
                high = mid
        end = bounds[low - 1] if low and bounds[low - 1] > start else start
        if end == start:                               # one token is over the limit by itself: cut between characters
            end = start + 1
            while end < len(word) and tokens(word[start:end + 1]) <= limit:
                end += 1
        yield word[start:end]
        start = end


def _sentences(block: str):
    """The block cut after each sentence; the white space stays with the sentence before it."""
    start = 0
    for m in _SENTENCE.finditer(block):
        yield block[start:m.end()]
        start = m.end()
    if start < len(block):
        yield block[start:]


def _pieces(block: str, limit: int):
    """A block too long for one part, cut at sentences, then at words, then inside a word. The pieces join back to
    the block."""
    for sentence in _sentences(block):
        if tokens(sentence) <= limit:
            yield sentence
            continue
        chunk, size = [], 0
        for spaced in re.findall(r"[^ ]+ *| +", sentence):
            for w in ([spaced] if tokens(spaced) <= limit else _cut_word(spaced, limit)):
                n = tokens(w)
                if chunk and size + n > limit:
                    yield "".join(chunk)
                    chunk, size = [], 0
                chunk.append(w)
                size += n
        yield "".join(chunk)


def split_parts(lines: list, limit: int = PART_TOKENS) -> list:
    """The passage as one string, or as numbered parts of at most `limit` tokens, cut between paragraphs. The parts
    join back to the passage, character for character."""
    whole = "\n".join(lines)
    if tokens(whole) <= limit:
        return [whole]
    cut = re.split(r"(\n{2,})", whole)                  # paragraph, break, paragraph, ...
    blocks, head = [], ""
    for text, gap in zip(cut[::2], cut[1::2] + [""]):
        if text.startswith("#"):
            head += text + gap                         # a heading goes with the text under it
            continue
        blocks.append(head + text + gap)
        head = ""
    blocks.append(head)
    parts, cur, size = [], [], 0
    for block in filter(None, blocks):
        for piece in ([block] if tokens(block) <= limit else _pieces(block, limit)):
            n = tokens(piece)
            if cur and size + n > limit:
                parts.append("".join(cur))
                cur, size = [], 0
            cur.append(piece)
            size += n
    if cur:
        parts.append("".join(cur))
    return parts


# ---------------------------------------------------------------- labels

LABEL_CHARS = 80                     # per language
PAGE_CHILDREN = 60
PAGE_LIMIT = 4000                    # o200k tokens of a whole get_structure answer
PAGE_SPARE = 100                     # kept free: the items are counted one by one
_LETTERS = re.compile("[A-Za-zא-ת]")
_MARKUP = re.compile(r"^(?:#+\s|\[[^\]]{0,12}\]$|\([^)]{0,4}\)$)")


def first_words(line: str, limit: int = LABEL_CHARS) -> tuple:
    """(the first meaningful words of a line, cut at a word; whether anything was cut). Empty when the line holds
    only markers and numbers."""
    words = line.split()
    while words and (not _LETTERS.search(words[0]) or _MARKUP.match(words[0])
                     or re.fullmatch(r"[א-ת]{1,3}[.)׳']|§+", words[0])):
        words.pop(0)
    out, size = [], 0
    for w in words:
        if out and size + len(w) + 1 > limit:
            return " ".join(out) + "…", True
        out.append(w)
        size += len(w) + 1
    return " ".join(out)[:limit * 2], False


def snippet_label(body: list, limit: int = LABEL_CHARS) -> tuple:
    """(label, source) from a node's own lines: its first Hebrew and first English words. A line that is only a
    marker is passed over, and kept as it stands when the text has nothing else. The source is "text" when the label
    is the whole text, else "snippet"."""
    he = en = None
    lines = [x for x in body if x.strip() and not x.startswith("#")]
    for line in lines:
        hebrew = len("".join(_HEBREW.findall(line))) * 2 > len(line.replace(" ", ""))
        if (he if hebrew else en):
            continue
        pick = first_words(line, limit)
        if not pick[0]:
            continue
        if hebrew:
            he = pick
        else:
            en = pick
        if he and en:
            break
    picks = [p for p in (he, en) if p]
    label = " | ".join(p[0] for p in picks)
    cut = any(c for _, c in picks)
    if not label and lines:
        raw = " ".join(lines[0].split())
        label, cut = raw[:limit], len(raw) > limit
    whole = len(lines) <= 2 and not cut
    return label, "text" if whole else "snippet"


def page_tokens(value) -> int:
    """Exact o200k tokens of a value as the service writes it."""
    return count_tokens(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


class Structure:
    """get_structure: one level of a scope tree, a page at a time, the query's matches first."""

    def __init__(self, library: Library):
        self.lib = library

    def _matches(self, slug: str, node: int, kids: list, query: str) -> dict:
        """{child row: matching sentence}, best first: each hit under `node` counts for the child that holds it."""
        rows = self.lib.rows(slug)
        out = {}
        wanted = set(kids)
        spans = self._spans(slug, kids)
        for h in self.lib.searcher.search(query, limit=200, scope=slug):
            i = rows.by_ref.get(h["ref"])
            while i is not None and i not in wanted:
                i = rows.parent[i]
            if i is None and spans:          # an alternate layout: the passage falls inside a child's range
                at = links.parse_ref(h["ref"])
                i = next((k for k, (book, lo, hi) in spans.items() if at and at[0] == book and lo <= at[1] <= hi), None)
            if i is not None and i not in out:
                out[i] = {"ref": h["ref"], "sentence": h["snippet"]}
        return out

    def _spans(self, slug: str, kids: list) -> dict:
        """{child row: (book, first key, last key)} for children named by a range, such as an aliyah."""
        out = {}
        for k in kids:
            inner = _REF_LIST_NODE.search(self.lib.rows(slug).rows[k]["ref"])
            span = links.parse_ref(inner.group("range")) if inner else None
            if span:
                out[k] = span
        return out

    def _label(self, slug: str, i: int, notes: dict, read) -> tuple:
        rows = self.lib.rows(slug)
        row = rows.rows[i]
        summary, note = notes.get(row["ref"], ("", ""))
        for text, source in ((summary, "summary"), (note, "note")):
            label = first_words(text, 2 * LABEL_CHARS)[0] if text else ""
            if label:
                return label, source
        first = i
        while not rows.rows[first]["leaf"] and rows.children[first]:
            first = rows.children[first][0]
        label, source = self._leaf_label(slug, rows.rows[first], read)
        if not _LETTERS.search(label):          # the first passage may hold no words while a later one does
            j = first + 1
            while j < len(rows.rows) and rows.rows[j]["level"] > row["level"]:
                if rows.rows[j]["leaf"]:
                    later = self._leaf_label(slug, rows.rows[j], read)
                    if _LETTERS.search(later[0]):
                        return later[0], "snippet"
                j += 1
        if first != i and label:
            source = "snippet"
        return label, source

    def _leaf_label(self, slug: str, leaf_row: dict, read) -> tuple:
        body = read(leaf_row["line_start"] + 1, leaf_row["line_end"])
        inner = _REF_LIST_NODE.search(leaf_row["ref"])
        card = self.lib.scope_card(slug)
        if leaf_row["leaf"] and inner and slug not in self.lib.cards.primary(card["work_slug"]):
            first = split_range(inner.group("range"))[0]          # an alternate layout lists refs, not text
            if first:
                try:
                    body = self.lib.passage_lines(first)[2]
                except NotFound:
                    pass
        return snippet_label(body)

    def get(self, scope: str, node: str = "", query: str = "", page: int = 1) -> dict:
        card = self.lib.scope_card(scope)
        rows = self.lib.rows(scope)
        if not rows.rows:
            raise NotFound(f"scope {scope!r} is empty")
        parent = rows.by_ref.get(node) if node else 0
        if parent is None:
            prefix = node + ":"                    # a section with no node of its own, such as a daf in a perek
            kids = [i for i, r in enumerate(rows.rows) if r["leaf"] and r["ref"].startswith(prefix)]
            if not kids:
                raise NotFound(f"no node {node!r} in scope {scope!r}")
            parent_ref, parent_he = node, rows.rows[kids[0]]["he_ref"].rsplit(":", 1)[0]
        else:
            kids = rows.children[parent]
            parent_ref, parent_he = rows.rows[parent]["ref"], rows.rows[parent]["he_ref"]
        matches = {}
        if query and kids:
            matches = self._matches(scope, parent, kids, query)
        order = list(matches) + [k for k in kids if k not in matches]
        notes = self.lib.notes(scope)
        span = (min((rows.rows[i]["line_start"] for i in order), default=1),
                max((rows.rows[i]["line_end"] for i in order), default=1))
        lines = self.lib.lines(scope, *span) if order else []

        def read(first, last):
            if first >= span[0] and last <= span[1]:
                return lines[first - span[0]:last - span[0] + 1]
            return self.lib.lines(scope, first, last)

        def child_of(i):
            row = rows.rows[i]
            label, source = self._label(scope, i, notes, read)
            child = {"ref": row["ref"], "he_ref": row["he_ref"], "label": label, "label_source": source}
            if rows.children[i]:
                child["children"] = len(rows.children[i])
            if i in matches:
                child["match"] = matches[i]["sentence"][:200]
                if matches[i]["ref"] != row["ref"]:
                    child["match_ref"] = matches[i]["ref"]
            return child

        out = {"scope": scope, "title": card.get("en_title", ""), "he_title": card.get("he_title", ""),
               "node": parent_ref, "he_ref": parent_he, "total_children": len(order), "page": page,
               "pages": len(order), "children": []}
        if not kids:
            out["note"] = "This node has no children: read it with get_content."
        key = (str(self.lib._path(scope, ".sidecar.jsonl")), node, query)
        sizes = self.lib.page_sizes(key, scope)
        if sizes is None:
            every = [child_of(i) for i in order]
            budget = PAGE_LIMIT - PAGE_SPARE - page_tokens(out)
            sizes = [len(p) for p in paginate(every, budget, PAGE_CHILDREN, lambda c: page_tokens(c) + 1)]
            self.lib.keep_page_sizes(key, scope, sizes)
        else:
            every = None
        pages = len(sizes)
        if not 1 <= page <= pages:
            raise NotFound(f"page {page} of {pages} does not exist")
        first = sum(sizes[:page - 1])
        shown = range(first, first + sizes[page - 1])
        out["children"] = [every[n] if every else child_of(order[n]) for n in shown]
        out["pages"] = pages
        return out


# ---------------------------------------------------------------- browsing

PAGE_TOKENS = 3400                   # the items of one page; with the envelope a page stays under 4,000


def paginate(items: list, limit: int = PAGE_TOKENS, most: int = None, size_of=None) -> list:
    """The items cut into pages of at most `limit` tokens (and `most` items); one larger item has its own page."""
    # by default the larger of the real count and the corpus estimate, which is higher on plain Hebrew
    size_of = size_of or (lambda item: max(page_tokens(item) + 1, tokens(json.dumps(item, ensure_ascii=False))))
    pages, cur, size = [], [], 0
    for item in items:
        n = size_of(item)
        if cur and (size + n > limit or len(cur) == most):
            pages.append(cur)
            cur, size = [], 0
        cur.append(item)
        size += n
    pages.append(cur)
    return pages


class Browser:
    """list_scopes: the category tree (category, corpus, work) and the scopes of one work."""

    def __init__(self, library: Library):
        self.lib = library

    def _work(self, card: dict) -> dict:
        out = {"work": card["slug"], "title": card["en_title"], "he_title": card.get("he_title", "")}
        if card.get("author"):
            out["author"] = card["author"]
        primary = self.lib.cards.primary(card["slug"])
        if len(primary) == 1:
            out["scope"] = primary[0]
        else:
            out["scopes"] = len(primary)
        if card.get("description"):
            out["about"] = card["description"][:100]
        return out

    def work_items(self, work: str) -> tuple:
        cards = self.lib.cards
        slug = work if work in cards.works else cards.by_title.get(work)
        if slug is None:
            raise NotFound(f"no work {work!r}")
        primary = set(cards.primary(slug))
        items = []
        for s in cards.work_scopes[slug]:
            c = cards.scopes[s]
            rng = c.get("ref_range") or {}
            item = {"scope": s, "title": c.get("en_title", ""), "he_title": c.get("he_title", ""),
                    "range": f"{rng.get('first', '')} .. {rng.get('last', '')}", "passages": c.get("segments", 0)}
            if s not in primary:
                item["layout"] = c.get("layout", "")
            items.append(item)
        return {"work": slug, "title": cards.works[slug]["en_title"]}, items

    def category_items(self, path: str, corpus: str = "") -> tuple:
        cards = self.lib.cards
        parts = [p for p in path.split("/") if p]
        works = [c for c in cards.works.values()
                 if (not corpus or c.get("corpus") == corpus) and (c.get("category_path") or [])[:len(parts)] == parts]
        if not works:
            raise NotFound(f"no works under category {path!r}" + (f" and corpus {corpus!r}" if corpus else ""))
        groups, direct = {}, []
        for c in works:
            cp = c.get("category_path") or []
            if len(cp) > len(parts):
                groups[cp[len(parts)]] = groups.get(cp[len(parts)], 0) + 1
            else:
                direct.append(c)
        if len(works) <= 40:                      # a small shelf is listed whole
            groups, direct = {}, works
        items = []
        for name, n in groups.items():
            full = "/".join(parts + [name])
            item = {"category": full, "works": n}
            he = (cards.groups.get(f"cat:{full}") or cards.groups.get(f"corpus:{full}") or {}).get("he_title")
            if he:
                item["he_title"] = he
            items.append(item)
        items += [self._work(c) for c in direct]
        head = {"category": path, "works": len(works)}
        if corpus:
            head["corpus"] = corpus
        return head, items

    def list(self, category: str = "", corpus: str = "", work: str = "", page: int = 1) -> dict:
        head, items = self.work_items(work) if work else self.category_items(category.strip("/"), corpus)
        pages = paginate(items)
        if not 1 <= page <= len(pages):
            raise NotFound(f"page {page} of {len(pages)} does not exist")
        return dict(head, page=page, pages=len(pages), total=len(items), items=pages[page - 1])
