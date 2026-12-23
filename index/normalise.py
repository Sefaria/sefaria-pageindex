"""The one Hebrew and English normaliser, used for both indexing and querying (Step 24).

Hebrew: niqqud, cantillation and invisible marks are dropped; maqaf, paseq and sof pasuq separate words; gershayim
and geresh inside a word are removed (רש"י is one word); the written forms of the divine name (ה', ד', יי, יְיָ)
become יהוה; final letters are unified. `words` keeps each word whole (the `he` field, the exact-form match);
`stem` also strips leading ו ה ב כ ל מ ש ד while at least 3 letters remain (the `he_norm` field).

English: lower case and the Snowball English stemmer, through tantivy's own analyzer.
"""
import re
import unicodedata
from functools import lru_cache

import tantivy

PREFIXES = "והבכלמשד"
ROOT_PREFIXES = "שמ"                # stripped as prefixes, yet often the first letter of a root: שמטה, משכן
ARTICLES = "והבכל"
ATTACHED = ("", "ו", "ה", "ב", "כ", "ל", "מ", "ש", "ד", "וה", "וב", "וכ", "ול", "ומ", "וש", "שב", "שה", "של", "שמ",
            "מה", "מש", "כש", "וכש", "דה", "וד", "ושה")
MIN_LETTERS = 3
NORMALISER_VERSION = "1"

_DROP = [c for c in range(0x0591, 0x05C8) if c not in (0x05BE, 0x05C0, 0x05C3, 0x05C6)]
_DROP += [0x034F, 0x00AD, 0xFEFF] + list(range(0x200B, 0x2010)) + list(range(0x202A, 0x202F))
_TABLE = {c: None for c in _DROP}
_TABLE.update({0x05BE: " ", 0x05C0: " ", 0x05C3: " ", 0x05C6: " "})
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")

_PRESENTATION = re.compile("[\ufb1d-\ufb4f]")
_QUOTES = "\"'׳״“”‘’"
_DIVINE = re.compile(rf"(?<![א-ת{_QUOTES}])(?:[הד][{_QUOTES}](?![א-ת])|י[{_QUOTES}]{{1,2}}י(?![א-ת])|יי(?![א-ת{_QUOTES}]))")
_INNER_QUOTE = re.compile(rf"(?<=[א-ת])[{_QUOTES}]+(?=[א-ת])")
_HE_WORD = re.compile("[א-ת]+")


def clean(text: str) -> str:
    """Niqqud-free text with the divine name spelled out and intra-word quotes removed (finals still as written)."""
    if not text:
        return ""
    if _PRESENTATION.search(text):
        text = unicodedata.normalize("NFKD", text)
    text = text.translate(_TABLE)
    text = _DIVINE.sub("יהוה", text)
    return _INNER_QUOTE.sub("", text)


def words(text: str) -> list:
    """The Hebrew words of `text`, whole (no prefix stripping), niqqud-free, finals unified."""
    return _HE_WORD.findall(clean(text).translate(_FINALS))


@lru_cache(maxsize=400_000)
def stem(word: str) -> str:
    """Strip prefix letters from one already normalised word, keeping at least MIN_LETTERS letters."""
    i = 0
    while len(word) - i > MIN_LETTERS and word[i] in PREFIXES:
        i += 1
    return word[i:]


def stems(text: str) -> list:
    return [stem(w) for w in words(text)]


def english_analyzer():
    return (tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple())
            .filter(tantivy.Filter.remove_long(40))
            .filter(tantivy.Filter.lowercase())
            .filter(tantivy.Filter.stemmer("english"))
            .build())


_ENGLISH = english_analyzer()
_LATIN = re.compile(r"[A-Za-z][A-Za-z'’]*|[0-9]+")


def english_stems(text: str) -> list:
    """Stems of the Latin-script words and numbers of `text`."""
    return _ENGLISH.analyze(" ".join(_LATIN.findall(text or "")))


def mixed(text: str) -> str:
    """One space-joined token string for short mixed-language fields (title, note, toc)."""
    return " ".join(stems(text) + english_stems(text))


def spelling_variants(word_stem: str, limit: int = 12) -> list:
    """Likely other spellings of a Hebrew stem: plene/defective ו and י, and the ים/ין plural endings."""
    out = []
    n = len(word_stem)
    if n >= 3:
        for i in range(1, n):
            if word_stem[i] in "וי" and n > MIN_LETTERS:
                out.append(word_stem[:i] + word_stem[i + 1:])
        for i in range(1, n):
            for c in "וי":
                if word_stem[i - 1] not in "וי" and word_stem[i] not in "וי":
                    out.append(word_stem[:i] + c + word_stem[i:])
        if word_stem.endswith("ינ") or word_stem.endswith("ימ"):
            out.insert(0, word_stem[:-1] + ("מ" if word_stem[-1] == "נ" else "נ"))
    seen = dict.fromkeys(v for v in out if v != word_stem)
    return list(seen)[:limit]


def root_letters_cut(word: str) -> str:
    """The letters of ROOT_PREFIXES that `stem` took off `word`, so that it may have cut into the root."""
    cut = word[:len(word) - len(stem(word))]
    return "".join(c for c in ROOT_PREFIXES if c in cut)


def query_forms(word: str, root: int = None) -> tuple:
    """(same, variants): the written forms of a query word that are matched whole, without stemming.

    `same` is the word without its article (from `root` on, when the caller knows where the root starts), with the
    ה, ת and ות endings; `variants` are the plene and defective spellings of those. Both carry every usual attached
    prefix. A spelling shorter than 4 letters is left out:
    dropping a ו or י there makes another word (מצוה and מצה, שיטה and שטה)."""
    base = word[root or 0:]
    while root is None and len(base) > MIN_LETTERS + 1 and base[0] in ARTICLES:
        base = base[1:]
    bases = [base]
    if base.endswith("ה") and len(base) > MIN_LETTERS:
        bases += [base[:-1] + "ת", base[:-1] + "ות"]
    elif base.endswith("ות") and len(base) > MIN_LETTERS + 1:
        bases += [base[:-2] + "ה", base[:-2] + "ת"]
    spelled = [v for b in bases for v in spelling_variants(b, 24) if len(v) > MIN_LETTERS]
    same = dict.fromkeys([word] + [a + b for b in bases for a in ATTACHED])
    variants = dict.fromkeys(a + v for v in spelled for a in ATTACHED)
    return list(same), [v for v in variants if v not in same]
