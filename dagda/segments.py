"""Seven-segment digits for the LCD readouts (meals gauges, exercise counters)."""

from __future__ import annotations

# Seven-segment digits: which segments each digit lights, and where each segment
# sits in a 24 x 44 cell.
SEVEN_SEG_DIGITS = {
    "0": "abcdef", "1": "bc", "2": "abdeg", "3": "abcdg", "4": "bcfg",
    "5": "acdfg", "6": "acdefg", "7": "abc", "8": "abcdefg", "9": "abcdfg",
}  # fmt: skip


def _hseg(y: int) -> str:
    return f"5,{y} 7,{y - 2} 17,{y - 2} 19,{y} 17,{y + 2} 7,{y + 2}"


def _vseg(x: int, y1: int, y2: int) -> str:
    return f"{x},{y1} {x + 2},{y1 + 2} {x + 2},{y2 - 2} {x},{y2} {x - 2},{y2 - 2} {x - 2},{y1 + 2}"


SEVEN_SEG_SHAPES = {
    "a": _hseg(3),
    "b": _vseg(20, 4, 21),
    "c": _vseg(20, 23, 40),
    "d": _hseg(41),
    "e": _vseg(4, 23, 40),
    "f": _vseg(4, 4, 21),
    "g": _hseg(22),
}


def seven_seg(number: int, width: int) -> list[list[dict]]:
    """A number as `width` seven-segment cells; unused leading cells stay dark.

    A number too big for the cells shows as all nines.
    """
    text = str(min(max(number, 0), 10**width - 1)).rjust(width)
    return [
        [
            {"points": pts, "on": name in SEVEN_SEG_DIGITS.get(ch, "")}
            for name, pts in SEVEN_SEG_SHAPES.items()
        ]
        for ch in text
    ]


def dashes(width: int) -> list[list[dict]]:
    """`width` cells showing only the middle bar, for a missing value."""
    return [[{"points": pts, "on": name == "g"} for name, pts in SEVEN_SEG_SHAPES.items()]] * width


def clock(text: str) -> list[list[dict]]:
    """Digits as given, keeping leading zeros ("0715")."""
    return [
        [
            {"points": pts, "on": name in SEVEN_SEG_DIGITS[ch]}
            for name, pts in SEVEN_SEG_SHAPES.items()
        ]
        for ch in text
    ]
