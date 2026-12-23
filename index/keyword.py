"""Keyword index (tantivy) over every leaf, every internal node and the scope cards of the library (Step 24).

One document per ref. A work is indexed from its primary layout: the `default` scopes, or the `by-perek` scopes when
the work has no default. The other layouts of the same work add only the internal nodes whose ref is not already
there, so a passage is never indexed twice. No embeddings and no model: BM25, phrases, field boosts, spelling
variants and a small prior that puts base texts before the books that quote them.

The index lives in `<build>/keyword`, a symlink swapped atomically when a full build finishes. A build writes into
`<build>/keyword.tmp`, commits as it goes and resumes from there. `refresh` replaces one scope's documents in place.
"""
import collections
import functools
import gzip
import hashlib
import json
import math
import multiprocessing
import os
import re
import shutil
import time
import typing
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

import tantivy

from index import normalise as nz
from spi.paths import BUILD_DIR, DATA_DIR

INDEX_NAME = "keyword"
SCHEMA_VERSION = "2"
MAX_WORKERS = 2                      # plus the writer process: at most 3
WRITER_HEAP = 384 * 1024 * 1024
WRITER_THREADS = 2
COMMIT_EVERY = 400_000
TYPED_BOOST, SAME_BOOST, VARIANT_BOOST, STEM_BOOST = 2.0, 1.2, 0.8, 0.05   # for _whole_forms
# For _shin_is_root: with the article, root nouns are at least 4.7% of the bare form, true prefixes at most 0.07%.
ARTICLE_SHARE, ARTICLE_MIN = 0.01, 5
MAX_FORMS = 32                        # scored per kind, the most frequent: keeps the time down
FORMS_CACHE = 256                     # words whose forms a Searcher remembers
CANDIDATES = 300
COMMON_SHARE = 0.06                  # a word in more than this share of documents counts only inside phrases

STORED = ("ref", "he_ref", "scope", "work", "title", "category", "kind", "text", "source")
FILTERS = ("scope", "work", "kind", "corpus", "author", "era", "lang")
KINDS = ("leaf", "node", "card")

_HAS_HE = re.compile("[א-ת]")


# ---------------------------------------------------------------- schema

def build_schema():
    b = tantivy.SchemaBuilder()
    for name in ("ref", "scope", "work", "kind", "corpus", "author", "era", "lang"):
        b.add_text_field(name, stored=name in STORED, tokenizer_name="raw", index_option="basic")
    for name in ("he_ref", "category", "source"):
        b.add_text_field(name, stored=True, tokenizer_name="raw", index_option="basic")
    b.add_facet_field("cat")
    b.add_text_field("he", tokenizer_name="whitespace")
    b.add_text_field("he_norm", tokenizer_name="whitespace")
    b.add_text_field("en", tokenizer_name="sef_en")
    for name in ("title_tok", "note", "toc"):
        b.add_text_field(name, tokenizer_name="whitespace")
    b.add_text_field("title", stored=True, tokenizer_name="raw", index_option="basic")
    b.add_bytes_field("text", stored=True, indexed=False)
    b.add_unsigned_field("rid", stored=False, indexed=False, fast=True)
    b.add_float_field("prior", stored=False, indexed=False, fast=True)
    return b.build()


def open_index(path) -> tantivy.Index:
    index = tantivy.Index(build_schema(), path=str(path))
    index.register_tokenizer("sef_en", nz.english_analyzer())
    return index


def rid(ref: str) -> int:
    return int.from_bytes(hashlib.blake2b(ref.encode("utf-8"), digest_size=8).digest(), "big")


# ---------------------------------------------------------------- reading the corpus

_PRIMARY_TOPS = {"Tanakh": 1.6, "Mishnah": 1.35, "Talmud": 1.35, "Halakhah": 1.2, "Midrash": 1.15}
_SECONDARY = re.compile("Commentary|Rishonim|Acharonim|Targum|Modern|Guides|Minor")


def prior_of(categories) -> float:
    """Base texts rank a little above the works that quote them."""
    c = list(categories or [])
    if not c or any(_SECONDARY.search(x) for x in c[1:]):
        return 1.0
    return _PRIMARY_TOPS.get(c[0], 1.0)


def load_toc(data_dir) -> dict:
    """{ref-like English title: "Hebrew toc titles"} from data/seed/toc_index."""
    out = collections.defaultdict(dict)
    for path in sorted(Path(data_dir, "seed", "toc_index").glob("*.json.gz")):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            shelf = json.load(f)
        for book in shelf.get("books", []):
            for e in book.get("entries", []):
                if len(e) > 5 and e[3]:
                    out[e[3]][f"{e[5]} {e[4]}".strip()] = None
    return {k: " ".join(v) for k, v in out.items()}


def load_cards(data_dir) -> dict:
    path = Path(data_dir, "cards.jsonl")
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return {c["id"]: c for c in (json.loads(line) for line in f if line.strip())}


def work_files(data_dir) -> list:
    return sorted(Path(data_dir, "scopes").glob("*.scopes.json"))


def primary_layout(scopes: list) -> str:
    return "default" if any(s["layout"] == "default" for s in scopes) else "by-perek"


def split_body(lines: list) -> str:
    return "\n".join(x for x in lines if x.strip())


def read_scope(data_dir, scope: dict):
    """(rows, bodies): the sidecar rows of one scope and, for each row, its own text lines (heading excluded)."""
    root = Path(data_dir, "scopes")
    md = (root / scope["file"]).read_text(encoding="utf-8").split("\n")
    rows = [json.loads(line) for line in (root / scope["sidecar"]).read_text(encoding="utf-8").split("\n")
            if line.strip()]
    bodies = [split_body(md[r["line_start"]:r["line_end"]]) if r["leaf"] else "" for r in rows]
    return rows, bodies


def tree_notes(data_dir, scope: dict) -> dict:
    """{ref: (summary, note)} for the nodes of the scope tree that carry either."""
    path = Path(data_dir, "scopes", scope["file"][:-3] + ".tree.json")
    if not path.exists():
        return {}
    out = {}
    stack = list(json.loads(path.read_text(encoding="utf-8")).get("structure", []))
    while stack:
        n = stack.pop()
        stack.extend(n.get("nodes", ()))
        summary = n.get("summary") or n.get("prefix_summary") or ""
        note = n.get("note") or ""
        if summary or note:
            out[n.get("ref") or n.get("title")] = (summary, note)
    return out


# ---------------------------------------------------------------- documents

def _doc(kind, ref, he_ref, meta, scope, text, *, source="text", title="", note="", toc="", search_text=None):
    body = text if search_text is None else search_text
    he = nz.words(body)
    return {
        "ref": ref, "he_ref": he_ref, "scope": scope, "work": meta["work"], "kind": kind,
        "title": title or meta["title"], "category": meta["category"], "source": source,
        "corpus": meta["corpus"], "author": meta["author"], "era": meta["era"], "lang": meta["lang"],
        "he": " ".join(he), "he_norm": " ".join(nz.stem(w) for w in he), "en": body,
        "title_tok": nz.mixed(f"{he_ref} {ref if kind != 'card' else ''} {title or meta['title']}"),
        "note": nz.mixed(note) if note else "", "toc": nz.mixed(toc) if toc else "",
        "text": text, "rid": rid(ref), "prior": meta["prior"],
    }


def _meta(rec: dict, cards: dict) -> dict:
    card = cards.get(f"work:{rec['slug']}", {})
    path = card.get("category_path") or []
    return {"work": rec["slug"], "title": rec["work"], "category": "/".join(path),
            "corpus": card.get("corpus") or "", "author": card.get("author") or "", "era": card.get("era") or "",
            "lang": card.get("languages") or [], "prior": prior_of(path)}


def _card_doc(card: dict, meta: dict, scope: str) -> dict:
    parts = [card.get("en_title", ""), card.get("he_title", ""), card.get("description", ""),
             card.get("author", ""), card.get("author_he", ""), "; ".join(card.get("top_sections") or [])]
    text = "\n".join(p for p in parts if p)
    return _doc("card", card["id"], card.get("he_title", ""), meta, scope, text, source="card",
                title=card.get("en_title", ""), toc=" ".join(card.get("category_path") or []))


def work_docs(data_dir, rec: dict, cards: dict, toc: dict) -> list:
    """Every document of one work (`rec` is its scopes.json)."""
    meta = _meta(rec, cards)
    main = primary_layout(rec["scopes"])
    ordered = sorted(rec["scopes"], key=lambda s: s["layout"] != main)
    docs, seen = [], set()
    if f"work:{rec['slug']}" in cards:
        docs.append(_card_doc(cards[f"work:{rec['slug']}"], meta, f"work:{rec['slug']}"))
    for scope in ordered:
        primary = scope["layout"] == main
        rows, bodies = read_scope(data_dir, scope)
        notes = tree_notes(data_dir, scope)
        slug = scope["slug"]
        first_leaf = None
        fallback = [""] * len(rows)          # for each node, the first leaf text under it
        for i in range(len(rows) - 1, -1, -1):
            if rows[i]["leaf"]:
                first_leaf = i
            elif first_leaf is not None and rows[first_leaf]["line_start"] <= rows[i]["line_end"]:
                fallback[i] = bodies[first_leaf]
        for i, row in enumerate(rows):
            ref, he_ref = row["ref"], row.get("he_ref", "")
            if ref in seen or (row["leaf"] and not primary):
                continue
            seen.add(ref)
            summary, note = notes.get(ref, ("", ""))
            both = " ".join(x for x in (summary, note) if x)
            if row["leaf"]:
                docs.append(_doc("leaf", ref, he_ref, meta, slug, bodies[i], note=both, toc=toc.get(ref, "")))
                continue
            if summary:
                text, source = summary, "summary"
            elif note:
                text, source = note, "note"
            else:
                text = f"{he_ref} {fallback[i][:300]}".strip() or ref
                source = "code"
            docs.append(_doc("node", ref, he_ref, meta, slug, text, source=source, note=both,
                             toc=toc.get(ref, ""), search_text=both))
        if primary and f"scope:{slug}" in cards:
            docs.append(_card_doc(cards[f"scope:{slug}"], meta, slug))
    return docs


def group_docs(cards: dict) -> list:
    """The corpus and category cards (they belong to no work)."""
    out = []
    for c in cards.values():
        if c["level"] in ("corpus", "category", "root"):
            path = c.get("category_path") or []
            meta = {"work": "", "title": c.get("en_title", ""), "category": "/".join(path), "corpus": "",
                    "author": "", "era": "", "lang": [], "prior": 1.0}
            out.append(_card_doc(c, meta, c["id"]))
    return out


def _facet(path: str):
    parts = [p.replace("/", "∕") for p in path.split("/") if p]
    return tantivy.Facet.from_string("/" + "/".join(parts)) if parts else None


def add_doc(writer, d: dict) -> None:
    doc = tantivy.Document()
    for name in ("ref", "he_ref", "scope", "work", "kind", "title", "category", "source", "corpus", "author", "era",
                 "he", "he_norm", "en", "title_tok", "note", "toc"):
        if d[name]:
            doc.add_text(name, d[name])
    for lang in d["lang"]:
        doc.add_text("lang", lang)
    facet = _facet(d["category"])
    if facet is not None:
        doc.add_facet("cat", facet)
    doc.add_bytes("text", d["text"].encode("utf-8"))
    doc.add_unsigned("rid", d["rid"])
    doc.add_float("prior", d["prior"])
    writer.add_document(doc)


# ---------------------------------------------------------------- build and refresh

_WORKER = {}


def _init_worker(data_dir):
    _WORKER.update(data=data_dir, cards=load_cards(data_dir), toc=load_toc(data_dir))


def _work_unit(path: str):
    rec = json.loads(Path(path).read_text(encoding="utf-8"))
    return rec, work_docs(_WORKER["data"], rec, _WORKER["cards"], _WORKER["toc"])


def _units(paths, data_dir, workers):
    """Yield (path, rec, docs), with at most `workers + 1` works in memory."""
    if workers <= 0:
        _init_worker(data_dir)
        for p in paths:
            yield (p, *_work_unit(str(p)))
        return
    context = multiprocessing.get_context("forkserver")     # the writer threads make a plain fork unsafe
    with ProcessPoolExecutor(max_workers=workers, mp_context=context, initializer=_init_worker,
                             initargs=(data_dir,)) as ex:
        todo = iter(paths)
        pending = {}
        while True:
            for p in todo:
                pending[ex.submit(_work_unit, str(p))] = p
                if len(pending) > workers:
                    break
            if not pending:
                return
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for f in done:
                yield (pending.pop(f), *f.result())


def index_path(build_dir=None) -> Path:
    return Path(build_dir or BUILD_DIR) / INDEX_NAME


def read_meta(path) -> dict:
    return json.loads(Path(path, "spi-meta.json").read_text(encoding="utf-8"))


def _write_json(path: Path, value) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _aliases(rec: dict) -> dict:
    """{alternate-layout scope: work}: those scopes hold no leaves of their own, so a filter on them means the work."""
    main = primary_layout(rec["scopes"])
    return {s["slug"]: rec["slug"] for s in rec["scopes"] if s["layout"] != main}


def build(data_dir=None, build_dir=None, scopes=None, workers=MAX_WORKERS, fresh=False, report=print,
          min_free_gb=0.0) -> dict:
    """Build the whole index (or only the works holding `scopes`) beside the live one, then swap."""
    data_dir = Path(data_dir or DATA_DIR)
    final = index_path(build_dir)
    tmp = final.with_name(INDEX_NAME + ".tmp")
    stamp = {"data": str(data_dir), "schema": SCHEMA_VERSION, "normaliser": nz.NORMALISER_VERSION,
             "scopes": sorted(scopes) if scopes else None}
    progress = {"stamp": stamp, "done": [], "docs": 0, "aliases": {}}
    try:
        old = json.loads((tmp / "progress.json").read_text(encoding="utf-8"))
        if old["stamp"] == stamp and not fresh:
            progress = old
    except (OSError, ValueError, KeyError):
        pass
    if not progress["done"]:
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    resumed = bool(progress["done"])
    index = open_index(tmp)
    writer = index.writer(heap_size=WRITER_HEAP, num_threads=WRITER_THREADS)
    paths = work_files(data_dir)
    if scopes:
        paths = [p for p in paths if set(scopes) & {s["slug"] for s in json.loads(p.read_text())["scopes"]}]
    done = set(progress["done"])
    todo = [p for p in paths if p.name not in done]
    if resumed:
        report(f"resume: {len(done)} works already committed, {len(todo)} to go")
    started, pending, n = time.time(), [], 0
    for path, rec, docs in _units(todo, str(data_dir), min(workers, MAX_WORKERS)):
        if resumed:                       # a commit may have landed just before the progress file was written
            writer.delete_documents_by_term("work", rec["slug"])
        for d in docs:
            add_doc(writer, d)
        progress["aliases"].update(_aliases(rec))
        pending.append(path.name)
        progress["docs"] += len(docs)
        n += len(docs)
        if n >= COMMIT_EVERY:
            writer.commit()
            progress["done"] += pending
            _write_json(tmp / "progress.json", progress)
            pending, n = [], 0
            report(f"works {len(progress['done'])}/{len(paths)} docs {progress['docs']} "
                   f"{time.time() - started:.0f}s available {available_gb():.1f} GB")
            while min_free_gb and available_gb() < min_free_gb:
                report(f"waiting: less than {min_free_gb} GB of memory available")
                time.sleep(30)
    if not scopes:
        writer.delete_documents_by_term("work", "")
        for d in group_docs(load_cards(data_dir)):
            writer.delete_documents_by_term("scope", d["scope"])
            add_doc(writer, d)
    writer.commit()
    writer.wait_merging_threads()
    index.reload()
    docs = index.searcher().num_docs
    _write_json(tmp / "spi-meta.json", dict(stamp, docs=docs, works=len(paths), aliases=progress["aliases"],
                                            built_at=time.strftime("%Y-%m-%dT%H:%M:%S%z")))
    (tmp / "progress.json").unlink(missing_ok=True)
    swap(tmp, final)
    return {"works": len(paths), "docs": docs, "seconds": round(time.time() - started, 1),
            "bytes": sum(f.stat().st_size for f in final.resolve().iterdir())}


def swap(tmp: Path, final: Path) -> None:
    """Make `final` (a symlink) point at the freshly built directory, atomically, and drop the previous one."""
    target = final.with_name(f"{final.name}-{time.time_ns()}")
    os.rename(tmp, target)
    old = final.resolve() if final.is_symlink() else None
    link = final.with_name(final.name + ".link")
    link.unlink(missing_ok=True)
    os.symlink(target.name, link)
    os.replace(link, final)
    if old and old != target and old.exists():
        shutil.rmtree(old)


def available_gb() -> float:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return float("inf")


def find_work(data_dir, scope: str) -> dict:
    for p in work_files(data_dir):
        rec = json.loads(p.read_text(encoding="utf-8"))
        if any(s["slug"] == scope for s in rec["scopes"]):
            return rec
    raise KeyError(f"no work has a scope {scope!r}")


def refresh(scope: str, data_dir=None, build_dir=None) -> int:
    """Replace one scope's documents in the live index (one commit). Returns the number of documents written."""
    data_dir = Path(data_dir or DATA_DIR)
    path = index_path(build_dir).resolve()
    rec = find_work(data_dir, scope)
    docs = [d for d in work_docs(data_dir, rec, load_cards(data_dir), load_toc(data_dir)) if d["scope"] == scope]
    index = open_index(path)
    writer = index.writer(heap_size=64 * 1024 * 1024, num_threads=1)
    writer.delete_documents_by_term("scope", scope)
    for d in docs:
        add_doc(writer, d)
    writer.commit()
    writer.wait_merging_threads()
    return len(docs)


# ---------------------------------------------------------------- parity

_REF_ONLY = re.compile(r"\(.+[-–].+\)$")


def parity(data_dir=None, build_dir=None) -> dict:
    """Compare the indexed leaves with every scope's sidecar.

    A primary-layout scope must hold exactly its sidecar's leaf refs, once each. An alternate-layout scope holds no
    leaf documents: each of its sidecar leaf refs (for a ref-only leaf, each ref it lists) must be indexed under
    the work's primary layout. `missing` counts scopes with an absent leaf; `mismatches` counts leaf refs that are
    absent, extra or duplicated."""
    data_dir = Path(data_dir or DATA_DIR)
    index = open_index(index_path(build_dir).resolve())
    searcher = index.searcher()
    schema = index.schema
    leaf = tantivy.Query.term_query(schema, "kind", "leaf")

    def rids(query) -> list:
        hits = searcher.search(query, limit=1_000_000, count=False).hits
        return searcher.fast_field_values("rid", [a for _, a in hits]) if hits else []

    res = {"scopes": 0, "primary": 0, "alternate": 0, "missing": 0, "mismatches": 0, "expected": 0, "bad": []}
    for path in work_files(data_dir):
        rec = json.loads(path.read_text(encoding="utf-8"))
        main = primary_layout(rec["scopes"])
        in_work = None
        for scope in rec["scopes"]:
            res["scopes"] += 1
            primary = scope["layout"] == main
            res["primary" if primary else "alternate"] += 1
            rows, bodies = read_scope(data_dir, scope)
            leaves = [(r["ref"], b) for r, b in zip(rows, bodies) if r["leaf"]]
            if primary:
                want = collections.Counter(rid(r) for r, _ in leaves)
                got = collections.Counter(rids(tantivy.Query.boolean_query([
                    (tantivy.Occur.Must, tantivy.Query.term_query(schema, "scope", scope["slug"])),
                    (tantivy.Occur.Must, leaf)])))
                res["expected"] += len(leaves)
                absent = sum((want - got).values())
                wrong = absent + sum((got - want).values())
            else:
                if in_work is None:
                    in_work = set(rids(tantivy.Query.boolean_query([
                        (tantivy.Occur.Must, tantivy.Query.term_query(schema, "work", rec["slug"])),
                        (tantivy.Occur.Must, leaf)])))
                refs = []
                for ref, body in leaves:
                    listed = body.split(", ") if rid(ref) not in in_work and _REF_ONLY.search(ref) else [ref]
                    refs.extend(listed)
                absent = wrong = sum(1 for r in refs if rid(r) not in in_work)
            if absent:
                res["missing"] += 1
            res["mismatches"] += wrong
            if wrong and len(res["bad"]) < 10:
                res["bad"].append((scope["slug"], wrong))
    res["indexed"] = searcher.search(leaf, limit=1).count
    if not res["mismatches"]:                  # leaf documents under a scope that no work lists
        res["mismatches"] = abs(res["indexed"] - res["expected"])
    return res


# ---------------------------------------------------------------- search

def _q_terms(query: str):
    he = nz.words(query)
    return he, [nz.stem(w) for w in he], nz.english_stems(query)


class Whole(typing.NamedTuple):
    """A query word matched by its written forms, not by its stem."""
    boosts: dict                          # {form: boost} of the forms scored one by one, MAX_FORMS of each kind
    rest: list                            # the word's own forms beyond those
    same: list                            # every indexed form of the word itself
    variants: list                        # every indexed form of its other spellings
    common: bool


class Searcher:
    def __init__(self, build_dir=None):
        path = index_path(build_dir).resolve()
        if not (path / "meta.json").exists():
            raise FileNotFoundError(f"no keyword index at {path}; run `spi kw build`")
        self.index = open_index(path)
        self.schema = self.index.schema
        self.searcher = self.index.searcher()
        # One snapshot per Searcher (a swapped or refreshed index gets a new one), so what it saw of a word holds.
        self._whole = functools.lru_cache(maxsize=FORMS_CACHE)(self._whole_of)
        try:
            self.aliases = read_meta(path).get("aliases", {})
        except OSError:
            self.aliases = {}

    def _term(self, field, value, boost=1.0):
        q = tantivy.Query.term_query(self.schema, field, value, "position")
        return q if boost == 1.0 else tantivy.Query.boost_query(q, boost)

    def _phrase(self, field, terms, slop, boost):
        return (tantivy.Occur.Should, tantivy.Query.boost_query(
            tantivy.Query.phrase_query(self.schema, field, terms, slop=slop), boost))

    def _common_count(self, docs: int) -> bool:
        return docs > max(1000, COMMON_SHARE * self.searcher.num_docs)

    def _common(self, field, value) -> bool:
        return self._common_count(self.searcher.doc_freq(field, value))

    def _idf(self, df: int) -> float:
        return math.log1p((self.searcher.num_docs - df + 0.5) / (df + 0.5))

    def _root_shin(self, word: str):
        """Where the root starts, if a ש the stemmer cut is the word's own letter as the corpus writes it; else None.

        A noun takes the article before its root (השמטה); a prefix ש never follows one (not השנאמר). Construct and
        plural forms rarely take it, so the ה ending of a ת or ות word is tried too."""
        df = self.searcher.doc_freq
        for i in range(len(word) - len(nz.stem(word))):          # earlier ש may be prefixes: שבשמיטה
            if word[i] != "ש":
                continue
            rest = word[i:]
            forms = [rest] + [rest[:-len(end)] + "ה" for end in ("ות", "ת") if rest.endswith(end)]
            if any(df("he", "ה" + f) >= max(ARTICLE_MIN, ARTICLE_SHARE * df("he", f)) for f in forms):
                return i
        return None

    def _whole_forms(self, he: list) -> dict:
        """{query word: Whole} for the words whose stem may have lost a root letter.

        The word as typed weighs most. A rarer form earns a higher BM25 idf, so its boost is scaled down by the
        ratio: another spelling never weighs more than the typed one only because it is rare."""
        return {word: found for word in he if (found := self._whole(word))}

    def _whole_of(self, word: str):
        """The Whole of one word, or None when its stem serves. Called through the cache `_whole`."""
        cut = nz.root_letters_cut(word)
        root = self._root_shin(word) if "ש" in cut else None
        if not cut or ("ש" in cut and root is None):
            return None
        same, variants = nz.query_forms(word, root)
        dfs = {form: df for form in same + variants if (df := self.searcher.doc_freq("he", form))}
        if not dfs:                          # a word the corpus never holds is left to its stem
            return None
        typed = self._idf(self.searcher.doc_freq("he", word))
        held = [[form for form in group if form in dfs] for group in (same, variants)]
        boosts = {}
        for forms, boost in zip(held, (SAME_BOOST, VARIANT_BOOST)):
            for form in sorted(forms, key=lambda f: (f != word, -dfs[f]))[:MAX_FORMS]:
                boosts[form] = TYPED_BOOST if form == word else boost * min(1.0, typed / self._idf(dfs[form]))
        rest = [form for form in held[0] if form not in boosts]
        # The sum counts a document once per form it holds, so it overestimates how common the word is.
        return Whole(boosts, rest, *held, self._common_count(sum(dfs.values())))

    def _holding(self, clauses: list, forms: list, limit: int) -> set:
        """The addresses, among the matches of `clauses`, of the documents that hold one of `forms`."""
        if not forms:
            return set()
        held = tantivy.Query.const_score_query(tantivy.Query.term_set_query(self.schema, "he", forms), 0.0)
        hits = self.searcher.search(tantivy.Query.boolean_query(clauses + [(tantivy.Occur.Must, held)]),
                                    limit=limit, count=False).hits
        return {(a.segment_ord, a.doc) for _, a in hits}

    def _word_clauses(self, he, he_stems, en, whole):
        """One best-field clause per query word; (clause, is_common)."""
        out = []
        for word, s in zip(he, he_stems):
            if word in whole:
                alts = [self._term("he", form, boost) for form, boost in whole[word].boosts.items()]
                if whole[word].rest:          # own forms past the cap: matched, at one low flat score
                    alts.append(tantivy.Query.term_set_query(self.schema, "he", whole[word].rest))
                # A cut ש turns one word into another (שמטה, מטה), so it takes no stem match at all. A cut מ mostly
                # leaves a related word (משכן, שכן): it stays, far below.
                if "ש" not in nz.root_letters_cut(word):
                    alts += [self._term(field, s, STEM_BOOST) for field in ("he_norm", "title_tok", "note", "toc")]
                out.append((tantivy.Query.disjunction_max_query(alts, 0.1), whole[word].common))
                continue
            alts = [self._term("he", word, 2.0), self._term("he_norm", s, 1.2), self._term("title_tok", s, 0.8),
                    self._term("note", s, 0.8), self._term("toc", s, 0.3)]
            alts += [self._term("he_norm", v, 0.4) for v in nz.spelling_variants(s)]
            out.append((tantivy.Query.disjunction_max_query(alts, 0.1), self._common("he_norm", s)))
        for s in en:
            alts = [self._term("en", s, 1.2), self._term("title_tok", s, 0.8), self._term("note", s, 0.8),
                    self._term("toc", s, 0.3)]
            out.append((tantivy.Query.disjunction_max_query(alts, 0.1), self._common("en", s)))
        return out

    def _query(self, query: str, whole: dict):
        he, he_stems, en = _q_terms(query)
        words = self._word_clauses(he, he_stems, en, whole)
        if not words:
            return None
        rare = [q for q, common in words if not common] or [q for q, _ in words]
        should = [(tantivy.Occur.Should, q) for q in rare]
        if len(rare) > 1:                    # documents holding every distinctive word
            should.append((tantivy.Occur.Should, tantivy.Query.boolean_query(
                [(tantivy.Occur.Must, q) for q in rare])))
        if len(he) > 1:
            should += [self._phrase("he", he, 0, 3.0), self._phrase("he", he, 4, 1.5)]
            # A stem that may have lost a root letter is another word (על השמטה, על המטה): no stem phrase holds one.
            trusted = [word not in whole for word in he]
            if all(trusted):
                should.append(self._phrase("he_norm", he_stems, 4, 1.0))
            should += [self._phrase("he_norm", he_stems[i:i + 2], 1, 0.5)
                       for i in range(len(he) - 1) if trusted[i] and trusted[i + 1]][:12]
        if len(en) > 1:
            should += [self._phrase("en", en, 1, 2.0), self._phrase("en", en, 8, 1.0)]
            should += [self._phrase("en", en[i:i + 2], 1, 0.4) for i in range(len(en) - 1)][:12]
        return tantivy.Query.boolean_query(should)

    def _filters(self, scope=None, work=None, category=None, kind=None, corpus=None, author=None, era=None,
                 lang=None) -> list:
        if scope and scope in self.aliases:
            scope, work = None, self.aliases[scope]
        if work and not self.searcher.doc_freq("work", work):
            work = re.sub(r"[^a-z0-9]+", "-", work.lower()).strip("-")      # an English title
        out = []
        for field, value in (("scope", scope), ("work", work), ("kind", kind), ("corpus", corpus),
                             ("author", author), ("era", era), ("lang", lang)):
            if isinstance(value, list):          # any of these
                out.append(tantivy.Query.term_set_query(self.schema, field, value))
            elif value:
                out.append(tantivy.Query.term_query(self.schema, field, value))
        if category:
            out.append(tantivy.Query.term_query(self.schema, "cat", _facet(category)))
        return out

    def search(self, query: str, limit: int = 10, **filters) -> list:
        """Hits (ref, he_ref, scope, work, category, title, kind, score, snippet, source), best first."""
        return self.page(query, limit, **filters)[0]

    def page(self, query: str, size: int = 10, number: int = 1, not_work: list = (), **filters) -> tuple:
        """(hits of page `number`, ranked candidates, whether more matched than were ranked).

        The pages slice the best CANDIDATES documents. For a one-word query matched by written forms, the documents
        holding the word itself come first, then those holding another spelling, then those only its stem matches."""
        if size < 1 or number < 1:
            raise ValueError("size and page number start at 1")
        he, he_stems, en = _q_terms(query)
        whole = self._whole_forms(he)
        q = self._query(query, whole)
        if q is None:
            return [], 0, False
        clauses = [(tantivy.Occur.Must, q)]
        clauses += [(tantivy.Occur.Must, tantivy.Query.const_score_query(f, 0.0)) for f in self._filters(**filters)]
        if not_work:
            clauses.append((tantivy.Occur.MustNot, tantivy.Query.term_set_query(self.schema, "work", list(not_work))))
        pool = max(size, CANDIDATES)
        hits = self.searcher.search(tantivy.Query.boolean_query(clauses), limit=pool + 1, count=False).hits
        capped, hits = len(hits) > pool, hits[:pool]
        if not hits:
            return [], 0, False
        tiers = []                            # the sets a document is looked for in, best first
        word = whole.get(he[0]) if len(he) == 1 and not en else None
        if word:                              # with a cut ש there is no stem match: what is not its own is a variant
            groups = [word.same] if "ש" in nz.root_letters_cut(he[0]) else [word.same, word.variants]
            tiers = [self._holding(clauses, forms, pool) for forms in groups]

        def tier(address) -> int:
            at = (address.segment_ord, address.doc)
            return next((n for n, held in enumerate(tiers) if at in held), len(tiers))
        priors = self.searcher.fast_field_values("prior", [a for _, a in hits])
        ranked = sorted(((tier(a), -score * p, i, a)
                         for i, ((score, a), p) in enumerate(zip(hits, priors))), key=lambda t: t[:3])
        plain = {s for word, s in zip(he, he_stems) if word not in whole}
        forms = {form: w for w, held in whole.items() for form in held.same + held.variants}
        out = []
        for _, negated, _, address in ranked[(number - 1) * size:number * size]:
            d = self.searcher.doc(address).to_dict()
            first = {k: (d.get(k) or [""])[0] for k in STORED if k != "text"}
            text = bytes(d["text"][0]).decode("utf-8") if d.get("text") else ""
            first["score"] = round(-negated, 3)
            first["snippet"] = (snippet(text, set(he_stems), set(en), plain=plain, forms=forms)
                                or first["he_ref"] or first["ref"])
            out.append(first)
        return out, len(ranked), capped


_SENTENCE = re.compile(r"(?<=[.!?׃:])\s+|\n+")
_TOKEN = re.compile(r"\S+")


def snippet(text: str, he_stems: set, en_stems: set, width: int = 280, *, plain: set = None,
            forms: dict = None) -> str:
    """The sentence matching most query words, cut to a window of about `width` characters around the match.

    A Hebrew query word is found by its stem (`plain`, all of `he_stems` unless given) or, when its stem is not to
    be trusted, whole by one of its `forms` {form: query word}. Sentences equal in that are told apart by the stems."""
    plain = he_stems if plain is None else plain
    forms = forms or {}

    def held(part: str) -> tuple:
        """(query words found, stems found): the Hebrew and English matches in `part`."""
        stems_, words_ = set(), set()
        if he_stems and _HAS_HE.search(part):
            words_ = nz.words(part)
            stems_ = he_stems.intersection(nz.stem(w) for w in words_)
        english = en_stems.intersection(nz.english_stems(part)) if en_stems else set()
        sure = (stems_ & plain) | {forms[w] for w in words_ if w in forms}
        return len(sure) + len(english), len(stems_) + len(english)

    best, best_key = "", (-1, -1, 0)
    for i, sentence in enumerate(s for s in _SENTENCE.split(text) if s.strip()):
        key = (*held(sentence), -i)
        if key > best_key:
            best, best_key = sentence.strip(), key
    if len(best) <= width:
        return best
    start = 0
    for m in _TOKEN.finditer(best):
        found = held(m.group())
        if found[0] if best_key[0] else found[1]:
            start = max(0, m.start() - width // 4)
            break
    start = best.rfind(" ", 0, start) + 1
    cut = best[start:start + width]
    if start + width < len(best):
        cut = cut.rsplit(" ", 1)[0] + "…"
    return ("…" if start else "") + cut
