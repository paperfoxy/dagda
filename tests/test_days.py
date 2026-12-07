from datetime import date, timedelta

from dagda.days import heatmap_first

TODAY = date(2026, 12, 9)  # a Wednesday
THIS_WEEK = date(2026, 12, 7)
W = timedelta(weeks=1)


def test_heatmap_ends_on_this_week_by_default():
    assert heatmap_first(TODAY, THIS_WEEK, 12) == THIS_WEEK - 11 * W
    assert heatmap_first(TODAY, THIS_WEEK - 11 * W, 12) == THIS_WEEK - 11 * W


def test_heatmap_scrolls_only_past_an_edge():
    # Past the left edge: the selected week sits on the left edge.
    assert heatmap_first(TODAY, THIS_WEEK - 13 * W, 12) == THIS_WEEK - 13 * W
    # Past the right edge (a future week): it sits on the right edge.
    assert heatmap_first(TODAY, THIS_WEEK + W, 12) == THIS_WEEK - 10 * W


def test_heatmap_keeps_its_window_while_the_week_is_inside_it():
    keep = THIS_WEEK - 14 * W
    assert heatmap_first(TODAY, keep + 5 * W, 12, keep) == keep
    assert heatmap_first(TODAY, keep - W, 12, keep) == keep - W
    assert heatmap_first(TODAY, keep + 12 * W, 12, keep) == keep + W
