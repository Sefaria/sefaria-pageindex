"""Row gates for Hebrew summaries (code, no model).

The English gate "every Hebrew word of the summary is in the source" would reject almost every Hebrew summary, so it
is replaced here by narrower checks: the reply is in Hebrew; a quoted phrase is in the source, in order; an acronym,
a name after a title (רבי X, רב X, X בר Y) and a well-known name are in the source; a ref (marker or book name plus a
numeral) and a number in digits are in the source.

NOT caught: an invented claim in ordinary words, a false quotation given without quote marks, a name that has no
title and is not in NAMES (places included), a ref spelled out in words ("הפרק השלישי")."""
from __future__ import annotations

import re

from jobs.common import MAX_WORDS_HE, _FINALS, _NIKKUD

HEBREW_SHARE = 0.10     # of the source's letters; under it the work has no Hebrew text to speak of

_LETTER = "א-ת"
_QUOTES = "\"״“”„«»"
# gershayim of an acronym or numeral (רמב"ם, י״ד): a quote mark with one or two letters after it, inside a word
_GERSHAYIM = re.compile(rf"(?<=[{_LETTER}])[\"״”“](?=[{_LETTER}]{{1,2}}(?![{_LETTER}]))")
_APOSTROPHE = re.compile(rf"(?<=[{_LETTER}])['׳’](?=[{_LETTER}])")
_WORD = re.compile(rf"[{_LETTER}]+")
_PREFIXES = "והבלמשכד"

CUES = {w.translate(_FINALS) for w in ("רבי", "ר", "רב", "רבן", "רבינו", "רבנו", "בר", "בן")}
NOT_NAMES = set("""של את או על אל אם לא כי גם זה הוא היא אשר אחד אחת אמר אומר שנה שנים שנות שתי שני שלוש שלושה
ארבע ארבעה חמש חמישה שש שישה שבע שבעה שמונה תשע תשעה עשר עשרה עשרים שלושים ארבעים מאה יום יומו חורין אדם ברית
עם אצל כך בית זוג לוי כהן ישראל
מתיר אוסר פוטר מחייב סובר מחלק מחמיר מקל חולק מודה דורש טוען סבר פוסק מביא מוסיף מבאר מפרש שואל משיב
ומתיר ואוסר ופוטר ומחייב""".split())
NOT_NAMES = {w.translate(_FINALS) for w in NOT_NAMES}
NAMES = {w.translate(_FINALS) for w in """אביי רבא רשי תוספות רמבם רמבן רשבא ריטבא קארו רמא שמאי הלל עקיבא מאיר
יוחנן לקיש אשי פפא הונא זירא ירמיה אליעזר אלעזר יהושע גמליאל ישמעאל שמעון יהודה יוסי אברהם יצחק יעקב משה אהרן דוד
שמואל אליהו ישעיהו יחזקאל מרדכי אסתר פרעה בלעם אונקלוס עזרא נחמיה""".split()}

_BOOKS = ("בראשית|שמות|ויקרא|במדבר|דברים|יהושע|שופטים|שמואל|מלכים|ישעיה|ישעיהו|ירמיה|ירמיהו|יחזקאל|תהלים|תהילים|משלי|"
          "איוב|קהלת|אסתר|דניאל|עזרא|ברכות|שבת|עירובין|פסחים|יומא|סוכה|ביצה|תענית|מגילה|חגיגה|יבמות|כתובות|נדרים|"
          "נזיר|סוטה|גיטין|קידושין|סנהדרין|מכות|שבועות|זבחים|מנחות|חולין|בכורות|ערכין|תמורה|כריתות|מעילה|נדה|"
          "בבא קמא|בבא מציעא|בבא בתרא|עבודה זרה|ראש השנה|מועד קטן")
_MARKERS = "פרק|דף|סימן|סעיף|פסוק|משנה|הלכה|עמוד|מזמור|סי'|ס\"ק"
_NUMERAL = rf"(?:\d+|[{_LETTER}]{{0,3}}[\"״][{_LETTER}](?![{_LETTER}])|[{_LETTER}]{{1,3}}['׳]|[{_LETTER}](?![{_LETTER}]))"
_REF = re.compile(rf"(?<![{_LETTER}])[{_PREFIXES}]{{0,3}}((?:{_MARKERS})\s+{_NUMERAL})")
# without a marker, "ה'" is the Name ("שבת ה'"), and a lone letter is a word
_BOOK_REF = re.compile(rf"(?<![{_LETTER}])[{_PREFIXES}]{{0,3}}((?:{_BOOKS})\s+(?!ה['׳])"
                       rf"(?:\d+|[{_LETTER}]{{0,3}}[\"״][{_LETTER}](?![{_LETTER}])|[{_LETTER}]{{1,2}}['׳]))")
_META = re.compile(r"(?:אני|איני|אינני)\s+(?:לא\s+)?(?:יכול|מסוגל)|אין באפשרותי|מודל(?:ים)? (?:ה)?שפה|"
                   r"להלן (?:ה)?(?:סיכום|תקציר)|לא ניתן לסכם|מצטער|```")


def _plain(text: str) -> str:
    """Nikkud and cantillation off; maqaf, paseq and sof pasuq become spaces; punctuation stays."""
    t = text.replace("\u05BE", " ").replace("\u05C0", " ").replace("\u05C3", " ")
    return _NIKKUD.sub("", t)


def _words(text: str) -> list[str]:
    t = _APOSTROPHE.sub("", _GERSHAYIM.sub("", _plain(text)))
    return [w.translate(_FINALS) for w in _WORD.findall(t)]


def _forms(word: str) -> set[str]:
    """The word with up to three prefix letters off, each without inner vav and yod (vocalised texts drop them)."""
    out = {word}
    for _ in range(3):
        if len(word) < 3 or word[0] not in _PREFIXES:
            break
        word = word[1:]
        out.add(word)
    return {_skeleton(w) for w in out}


def _skeleton(word: str) -> str:
    return word[0] + re.sub("[וי]", "", word[1:])


def has_hebrew(text: str) -> bool:
    """True when the source has enough Hebrew or Aramaic to be summarised in Hebrew."""
    he = len(re.findall(rf"[{_LETTER}]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return he > 0 and he / (he + latin) >= HEBREW_SHARE


def _quoted(summary: str) -> list[str]:
    t = _GERSHAYIM.sub("", _plain(summary))
    spans = re.findall(rf"[{_QUOTES}]([^{_QUOTES}]+)[{_QUOTES}]", t)
    return spans + re.findall(rf"(?<![{_LETTER}])'([^']{{2,}})'(?![{_LETTER}])", t)


def check_summary(summary: str, source: str) -> list[str]:
    """Reasons a Hebrew summary fails (empty list = pass). `source` is the node's text and Hebrew title."""
    if not isinstance(summary, str) or not summary.strip():
        return ["empty"]
    why = []
    if len(summary.split()) > MAX_WORDS_HE:
        why.append("too_long")
    he, latin = len(re.findall(rf"[{_LETTER}]", summary)), len(re.findall(r"[A-Za-z]", summary))
    if he + latin == 0 or he / (he + latin) < 0.9:
        why.append("wrong_language")
    src = _words(source)
    index = {f for w in src for f in _forms(w)}

    def found(word):
        return bool(_forms(word) & index)

    def in_order(phrase):
        """The words one after another in the source; only the first may differ by a prefix."""
        want = _words(phrase)
        return not want or any(_forms(want[0]) & _forms(src[i])
                               and all(_skeleton(want[k]) == _skeleton(src[i + k]) for k in range(1, len(want)))
                               for i in range(len(src) - len(want) + 1))

    if not all(in_order(q) for q in _quoted(summary)):
        why.append("quote_not_in_text")
    words = _words(summary)
    bad_name = any(not found(a.replace('"', "").replace("״", "").translate(_FINALS))
                   for a in re.findall(rf"[{_LETTER}]+[\"״][{_LETTER}]{{1,2}}(?![{_LETTER}])", _plain(summary)))
    for i, w in enumerate(words):
        bare = w[1:] if w[0] in "ודשלמ" and w[1:] in CUES else w
        if bare in CUES and i + 1 < len(words) and words[i + 1] not in NOT_NAMES:
            bad_name = bad_name or not found(words[i + 1])
        stripped = [w] + [w[k:] for k in (1, 2) if all(c in _PREFIXES for c in w[:k])]
        name = next((s for s in stripped if s in NAMES), None)
        bad_name = bad_name or (name is not None and not found(name))
    if bad_name:
        why.append("name_not_in_text")
    plain = _plain(summary)
    if not all(in_order(m.group(1)) for p in (_REF, _BOOK_REF) for m in p.finditer(plain)):
        why.append("ref_outside_node")
    if set(re.findall(r"\d+", summary)) - set(re.findall(r"\d+", source)):
        why.append("number_not_in_text")
    if _META.search(summary):
        why.append("meta_text")
    return why
