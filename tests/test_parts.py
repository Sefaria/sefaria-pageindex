"""The numbered parts of a long passage."""
import pytest

from search.library import split_parts, tokens

WORD = "".join(f"{i:05d}" for i in range(6000))


@pytest.mark.parametrize("lines", [
    [WORD],
    ["0123456789" * 3000],
    ["אבגדהוזחטי" * 3000],
    ["בְּרֵאשִׁ֖ית" * 2000],
    ["# Head", "", "", "Short line.  Then " + WORD + "\tand on. ", "", "", "## Tail"],
    ["One sentence of words. " * 2000, "", "   spaced    out    " * 2000],
])
def test_parts_are_bounded_and_join_back_to_the_passage(lines):
    parts = split_parts(lines, limit=800)
    assert len(parts) > 1
    assert max(tokens(p) for p in parts) <= 800
    assert "".join(parts) == "\n".join(lines)
