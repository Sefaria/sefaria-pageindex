import asyncio
import json

from runner import quotes

VERSE = "בְּרֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים אֵ֥ת הַשָּׁמַ֖יִם וְאֵ֥ת הָאָֽרֶץ׃\n\nWhen God began to create heaven and earth—"
TEXTS = {"Genesis 1:1": VERSE,
         "Berakhot 2a:2": "וַחֲכָמִים אוֹמְרִים: עַד חֲצוֹת. רַבָּן גַּמְלִיאֵל אוֹמֵר: עַד שֶׁיַּעֲלֶה עַמּוּד הַשַּׁחַר."}


def answer(prose, *rows):
    block = json.dumps([{"ref": r, "quote": q} for r, q in rows], ensure_ascii=False)
    return f"{prose}\n\n```citations\n{block}\n```"


def run(text, reread=None, read_refs=()):
    return asyncio.run(quotes.check(text, lambda ref: TEXTS.get(ref, ""), reread, read_refs))


def test_vowels_punctuation_and_html_do_not_matter():
    assert quotes.found("בראשית ברא אלהים", VERSE)
    assert quotes.found("when god began to create", VERSE)
    assert quotes.found("<b>עד חצות</b>, רבן גמליאל", TEXTS["Berakhot 2a:2"])
    assert quotes.found('רש"י', "רש״י על הפסוק") and quotes.found("אבל-העולם", "אבל־העולם")


def test_a_changed_word_or_part_of_a_word_fails():
    assert not quotes.found("בראשית ברא יהוה", VERSE)
    assert not quotes.found("בראש", VERSE)
    assert not quotes.found("", VERSE) and not quotes.found("...", VERSE)


def test_cuts_must_appear_in_order():
    assert quotes.found("בראשית ברא ... ואת הארץ", VERSE)
    assert quotes.found("בראשית […] הארץ", VERSE)
    assert not quotes.found("ואת הארץ ... בראשית ברא", VERSE)


def test_good_quotes_stay_and_get_a_sefaria_link():
    out = run(answer('נאמר "בראשית ברא אלהים את השמים" בתורה.', ("Genesis 1:1", "בראשית ברא אלהים את השמים")))
    assert not out.dropped and "citations" not in out.answer
    assert out.citations[0]["url"] == "https://www.sefaria.org/Genesis_1.1"


def test_a_failed_quote_gets_one_reread_and_the_exact_words_replace_it():
    asked = []

    async def reread(prompt):
        asked.append(prompt)
        return '[{"i": 0, "quote": "עד שיעלה עמוד השחר"}]'

    out = run(answer("הוא אומר: עד עלות השחר.", ("Berakhot 2a:2", "עד עלות השחר")), reread)
    assert len(asked) == 1 and out.reread == 1 and not out.dropped
    assert "עד שיעלה עמוד השחר" in out.answer and out.citations[0]["quote"] == "עד שיעלה עמוד השחר"


def test_a_quote_that_still_fails_is_dropped_and_counted():
    async def reread(prompt):
        return '[{"i": 0, "quote": "words that are not there either"}]'

    out = run(answer("He says “the sages permit it until morning” there.",
                     ("Berakhot 2a:2", "the sages permit it until morning")), reread)
    assert len(out.dropped) == 1 and not out.citations
    assert "permit it until morning" not in out.answer and quotes.DROPPED in out.answer


def test_a_ref_without_text_is_dropped_without_a_reread():
    async def reread(prompt):
        raise AssertionError("no passage to re-read")

    out = run(answer("x", ("Genesis 99:1", "anything at all here")), reread)
    assert [d["ref"] for d in out.dropped] == ["Genesis 99:1"]


def test_quotations_left_out_of_the_block_are_checked_too():
    out = run('The verse says “God created the world in one day” and “When God began to create”.',
              read_refs=["Genesis 1:1"])
    assert [d["quote"] for d in out.dropped] == ["God created the world in one day"]
    assert "When God began to create" in out.answer


def test_gershayim_inside_words_are_not_quotation_marks():
    assert quotes.inline_quotes('כתב רש"י על הפסוק וכן כתב הרמב"ם בפירושו') == []
    assert quotes.inline_quotes('he wrote "and it was so indeed" there') == ["and it was so indeed"]
    assert quotes.inline_quotes('a "term" alone') == []
