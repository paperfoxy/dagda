from datetime import date

import pytest

from agent.dates import resolve_date

TODAY = date(2026, 12, 2)  # a Wednesday


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, TODAY),
        ("today", TODAY),
        ("Yesterday", date(2026, 12, 1)),
        ("monday", date(2026, 11, 30)),
        ("last sunday", date(2026, 11, 29)),
        ("wednesday", TODAY),
        ("2026-11-20", date(2026, 11, 20)),
    ],
)
def test_resolve_date(text, expected):
    assert resolve_date(text, TODAY) == expected


@pytest.mark.parametrize("text", ["tomorrow", "2026-12-25", "the other day"])
def test_resolve_date_rejects(text):
    with pytest.raises(ValueError):
        resolve_date(text, TODAY)
