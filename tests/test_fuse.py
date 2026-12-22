import pytest

from search.fuse import RRF_K, rrf


def test_default_k_is_sixty():
    assert RRF_K == 60
    assert rrf([["a"]]) == [("a", pytest.approx(1 / 61))]


def test_items_in_both_lists_beat_items_in_one():
    fused = rrf([["a", "b", "c"], ["b", "d", "a"]])
    names = [item for item, _ in fused]
    assert names[0] in {"a", "b"}
    assert names.index("a") < names.index("c")
    assert names.index("b") < names.index("d")
    scores = dict(fused)
    assert scores["a"] == pytest.approx(1 / 61 + 1 / 63)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)


def test_only_ranks_count_not_raw_scores():
    # the caller never passes scores, so a list of ids is all rrf sees; order alone decides
    assert rrf([["x", "y"]]) == [("x", pytest.approx(1 / 61)), ("y", pytest.approx(1 / 62))]


def test_duplicate_inside_one_list_counts_once_at_best_rank():
    fused = dict(rrf([["a", "b", "a"]]))
    assert fused["a"] == pytest.approx(1 / 61)
    assert fused["b"] == pytest.approx(1 / 62)


def test_ties_keep_first_seen_order_and_empty_input():
    assert [i for i, _ in rrf([["p"], ["q"]])] == ["p", "q"]
    assert rrf([]) == []
    assert rrf([[], []]) == []


def test_k_zero_and_negative():
    assert dict(rrf([["a", "b"]], k=0))["a"] == pytest.approx(1.0)
    with pytest.raises(ValueError):
        rrf([["a"]], k=-1)
