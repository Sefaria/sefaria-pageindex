import pytest

from index import normalise as nz


def test_niqqud_cantillation_and_finals():
    assert nz.words("בְּרֵאשִׁ֖ית בָּרָ֣א אֱלֹהִ֑ים׃") == ["בראשית", "ברא", "אלהימ"]


def test_maqaf_separates_and_invisible_marks_go():
    assert nz.words("עַל־פְּנֵ֣י יְרוּשָׁלִָ͏ם") == ["על", "פני", "ירושלמ"]


def test_quotes_inside_a_word():
    assert nz.words('רש"י ורמב״ן') == ["רשי", "ורמבנ"]


@pytest.mark.parametrize("written", ["ה'", "ה׳", "יי", "י״י", "ד'"])
def test_divine_name_forms(written):
    assert nz.words(f"שמע ישראל {written} אלהינו")[2] == "יהוה"


def test_divine_name_rule_leaves_words_alone():
    assert nz.words("זה' היה") == ["זה", "היה"]


@pytest.mark.parametrize("word,stem", [("ובראשית", "ראשית"), ("בראשית", "ראשית"), ("משה", "משה"),
                                        ("והבית", "בית"), ("של", "של")])
def test_prefix_stripping_keeps_three_letters(word, stem):
    assert nz.stem(word) == stem


def test_index_and_query_agree():
    assert nz.stems("וְהַשָּׁמַיִם") == nz.stems("השמים")


def test_english():
    assert nz.english_stems("Loving neighbors, 3 times") == ["love", "neighbor", "3", "time"]


def test_spelling_variants():
    assert "תפילינ" in nz.spelling_variants("תפלינ")
    assert "תפלינ" in nz.spelling_variants("תפילינ")
    assert "ערבימ" in nz.spelling_variants("ערבינ")
