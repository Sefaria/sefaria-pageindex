"""Fill the segments a chosen version lacks from the export's merged version of the same language.

The chosen version is never replaced: a merged string is taken only where the chosen text has nothing (empty after
cleaning) at that index path. Two cases are refused and counted, because filling them is not safe:
  mismatch  the chosen text has a string where merged has a list (or the reverse): the index paths do not line up
  duplicate the merged segment's words are already in the chosen text of the same section under another index
            (the two versions segment the text differently), so filling would print the passage twice

The merged files are cached outside the snapshot (CACHE/<bucket path>) and pinned by sha256 in config/fills.json,
which the generator reads; a work that is not listed there is generated exactly as before.

Merged can hold a version that must not be a source (a machine translation). Such a work lists the versions that may
fill it, in order, as [{path, sha256, version}, ...] in place of the one merged file.
"""
import json
import os
import re
from pathlib import Path

from corpus.bucket import DEFAULT_DATA

REPO = Path(__file__).resolve().parents[1]
FILLS_PATH = REPO / "config" / "fills.json"
SHINGLE = 5
DUP_OVERLAP = 0.5


def cache_dir() -> Path:
    return Path(os.environ.get("SPI_MERGED_CACHE") or DEFAULT_DATA / "cache" / "merged")


_loaded = {}


def load_fills(path=None) -> dict:
    p = Path(path or os.environ.get("SPI_FILLS") or FILLS_PATH)
    try:
        key = (str(p), p.stat().st_mtime_ns)
    except OSError:
        return {"works": {}, "files": {}}
    if key not in _loaded:
        _loaded.clear()
        _loaded[key] = json.loads(p.read_text(encoding="utf-8"))
    return _loaded[key]


class Filled(str):
    """A segment taken from another version (survives cleaning in gen.flatten, so the leaf can record its source)."""
    version = "merged"

    @classmethod
    def of(cls, text, version):
        out = cls(text)
        out.version = version
        return out


def pins(entry) -> list:
    """The files that fill one language of a work, in order: one {path, sha256[, version]} or a list of them."""
    return entry if isinstance(entry, list) else [entry]


_NIKKUD = re.compile("[֑-ׇ]")
_NONWORD = re.compile(r"[^0-9a-zא-ת]+")
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")


def words(s: str) -> list:
    s = _NIKKUD.sub("", s.replace("־", " ")).lower().replace("״", "").replace("׳", "").replace('"', "")
    return _NONWORD.sub(" ", s.translate(_FINALS)).split()


def _shingles(w: list) -> list:
    return [hash(tuple(w[i:i + SHINGLE])) for i in range(len(w) - SHINGLE + 1)]


def flat(text, clean, path=(), out=None) -> dict:
    """{path (dict keys and list indexes): cleaned non-empty string}."""
    out = {} if out is None else out
    if isinstance(text, str):
        c = clean(text)
        if c:
            out[path] = c
    elif isinstance(text, list):
        for i, x in enumerate(text):
            flat(x, clean, path + (i,), out)
    elif isinstance(text, dict):
        for k, x in text.items():
            flat(x, clean, path + (k,), out)
    return out


def _section(path: tuple) -> tuple:
    """The part of the index path that names the section a segment is compared within (chapter, daf, ...)."""
    ints = 0
    for x in reversed(path):
        if not isinstance(x, int):
            break
        ints += 1
    return path[:-2] if ints >= 3 else path[:-1]


class _Filler:
    def __init__(self, chosen, clean, version="merged"):
        self.clean = clean
        self.version = version
        self.have = flat(chosen, clean)
        self.words = {}
        self.cache = {}
        self.stats = {"added": 0, "mismatch": 0, "duplicate": 0}
        self.added, self.refused = [], []

    def context(self, sec: tuple) -> set:
        if sec not in self.cache:
            if not self.words:
                self.words = {p: words(t) for p, t in self.have.items()}
                self.by_len = {}       # chosen words grouped by each section depth that is asked for
            n = len(sec)
            if n not in self.by_len:
                groups = {}
                for p in self.have:        # document order
                    groups.setdefault(p[:n], []).extend(self.words[p])
                self.by_len[n] = groups
            self.cache[sec] = set(_shingles(self.by_len[n].get(sec, [])))
        return self.cache[sec]

    def take(self, value, path):
        """The merged string at `path`, marked Filled, or None when it must not be added."""
        c = self.clean(value)
        if not c:
            return None
        if self.have:
            sh = _shingles(words(c))
            if sh:
                ctx = self.context(_section(path))
                if ctx and sum(1 for x in sh if x in ctx) / len(sh) >= DUP_OVERLAP:
                    self.stats["duplicate"] += 1
                    self.refused.append((path, "duplicate"))
                    return None
        self.stats["added"] += 1
        self.added.append(path)
        return Filled.of(value, self.version)

    def merge(self, chosen, merged, path=()):
        if isinstance(merged, str):
            if isinstance(chosen, str):
                if self.clean(chosen):
                    return chosen
                got = self.take(merged, path)
                return chosen if got is None else got
            if chosen and flat(chosen, self.clean):
                self._mismatch(merged, path)
                return chosen
            got = self.take(merged, path)
            return chosen if got is None else got
        if isinstance(merged, list):
            if isinstance(chosen, list):
                out = []
                for i in range(max(len(chosen), len(merged))):
                    c = chosen[i] if i < len(chosen) else None
                    out.append(self.merge(c, merged[i], path + (i,)) if i < len(merged) else c)
                return out
            if chosen is not None and flat(chosen, self.clean):
                self._mismatch(merged, path)
                return chosen
            return [self.merge(None, x, path + (i,)) for i, x in enumerate(merged)]
        if isinstance(merged, dict):
            if isinstance(chosen, dict):
                out = dict(chosen)
                for k, x in merged.items():
                    out[k] = self.merge(chosen.get(k), x, path + (k,))
                return out
            if chosen is not None and flat(chosen, self.clean):
                self._mismatch(merged, path)
                return chosen
            return {k: self.merge(None, x, path + (k,)) for k, x in merged.items()}
        return chosen

    def _mismatch(self, merged, path):
        for p in flat(merged, self.clean, path):
            if p not in self.have:
                self.stats["mismatch"] += 1
                self.refused.append((p, "mismatch"))


def fill(chosen, merged, clean, version="merged"):
    """(filled text, stats {added, mismatch, duplicate}, added paths, refused [(path, why)]).

    When nothing is added the chosen object itself is returned."""
    f = _Filler(chosen, clean, version)
    if merged is None:
        return chosen, f.stats, [], []
    out = f.merge(chosen, merged)
    return (out if f.added else chosen), f.stats, f.added, f.refused
