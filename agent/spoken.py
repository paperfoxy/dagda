"""Numbers and measures written in words, turned into digits (Ben, 23 Dec: "three pints of
cider" was refused as "no amount given" and asked about three times, where "3 pints" was
fine). The guards in agent.amounts read text through here, so how a number is written
never changes whether it counts."""

from __future__ import annotations

import re

_UNITS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip
_SMALL = {"one": 1, **_UNITS}

# Sizes everyone agrees on (UK), in ml or g: never something to ask about.
MEASURES = {
    "pint": 568, "litre": 1000, "liter": 1000, "teaspoon": 5, "tsp": 5, "tablespoon": 15,
    "tbsp": 15, "kilo": 1000, "ounce": 28,
}  # fmt: skip
# Words that make "a" or "one" a count: the measures, and lengths of time and distance.
_COUNTED = (
    r"(?:pints?|lit(?:re|er)s?|teaspoons?|tsps?|tablespoons?|tbsps?|kilos?|ounces?|cups?"
    r"|cans?|tins?|hours?|minutes?|miles?|kilomet(?:re|er)s?)"
)
# After "one" only: "the big one" and "no one" are not numbers.
_ONE_OF = rf"(?:{_COUNTED}|sets?|reps?|slices?|eggs?|glass(?:es)?|mugs?|bottles?|portions?)"

_small = "|".join(_SMALL)
_units = "|".join(_UNITS)
_tens = "|".join(_TENS)
_BELOW_100 = rf"(?:(?:{_tens})(?:[\s-](?:{_small}))?|{_units})"
_HUNDREDS = re.compile(
    rf"\b(a|a couple of|{_small}|\d+)\s+hundred(?:\s+(?:and\s+)?({_BELOW_100}|\d{{1,2}}))?\b"
)
_NUMBER = re.compile(rf"\b{_BELOW_100}\b")


def _value(words: str) -> int:
    return sum(_SMALL.get(w) or _TENS[w] for w in re.split(r"[\s-]+", words))


def _hundreds(match: re.Match) -> str:
    many, rest = match.groups()
    count = {"a": 1, "a couple of": 2}.get(many) or _SMALL.get(many) or int(many)
    extra = 0 if not rest else int(rest) if rest.isdigit() else _value(rest)
    return str(count * 100 + extra)


def _clock(hour: str, minute: int) -> str:
    return f"{int(hour)}:{minute:02d}"


def digits(text: str) -> str:
    """The text in lower case with number words as digits: "three pints" is "3 pints",
    "half seven" is "7:30", "an hour and a half" is "90 minutes"."""
    text = text.lower()
    text = re.sub(r"\bhalf a dozen\b", "6", text)
    text = re.sub(r"\b(?:a|one) dozen\b", "12", text)
    text = _HUNDREDS.sub(_hundreds, text)
    text = re.sub(r"\ba couple(?: of)?\b", "2", text)
    text = _NUMBER.sub(lambda m: str(_value(m.group())), text)
    text = re.sub(r"\b(?:an|one) hour and a half\b", "90 minutes", text)
    text = re.sub(r"\bhalf an? hour\b", "30 minutes", text)
    text = re.sub(r"\bquarter of an hour\b", "15 minutes", text)
    text = re.sub(r"\bthree quarters of an hour\b|\b3 quarters of an hour\b", "45 minutes", text)
    text = re.sub(r"\b(\d+|one) and a half\b", lambda m: f"{m[1].replace('one', '1')}.5", text)
    text = re.sub(rf"\bhalf (?:an? )?(?={_COUNTED}\b)", "0.5 ", text)
    hour = r"(1[0-2]|[1-9]|one)(?![\d:.]|\w)"
    for words, minute in ((r"half(?: past)?", 30), (r"quarter past", 15)):
        text = re.sub(
            rf"\b{words} {hour}", lambda m, at=minute: _clock(m[1].replace("one", "1"), at), text
        )
    text = re.sub(
        rf"\bquarter to {hour}",
        lambda m: _clock(str((int(m[1].replace("one", "1")) - 2) % 12 + 1), 45),
        text,
    )
    text = re.sub(rf"\ban? (?={_COUNTED}\b)", "1 ", text)
    text = re.sub(rf"\bone (?={_ONE_OF}\b)", "1 ", text)
    return re.sub(r"\bat one\b", "at 1", text)


_LENGTH = re.compile(r"\b\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?)\b", re.IGNORECASE)


def without_lengths(text: str) -> str:
    """The text without its lengths of time ("2 hours", "45 mins")."""
    return _LENGTH.sub(" ", text)


# A clock time in words needs a word that says it is one: "dinner for two" is not 14:00.
_CLOCK_WORDS = re.compile(
    rf"\b(at|from|to|till|til|until|by|around|about|before|after|past)\s+({_small})"
    r"(?:\s+(fifteen|thirty|forty[\s-]five))?\b"
)
_OCLOCK = re.compile(rf"\b({_small})(?=\s*(?:o'?clock|ish|am|pm)\b)")


def clock_digits(text: str) -> str:
    """The text with only its clock times turned into digits, and lengths taken out."""
    text = text.lower()
    text = re.sub(
        rf"\bhalf (?:past )?({_small})\b(?! \w+ hours?)",
        lambda m: _clock(str(_SMALL[m[1]]), 30) if _SMALL[m[1]] <= 12 else m[0],
        text,
    )
    text = re.sub(
        rf"\bquarter (past|to) ({_small})\b", lambda m: f"quarter {m[1]} {_SMALL[m[2]]}", text
    )

    def at(match: re.Match) -> str:
        minutes = {"fifteen": ":15", "thirty": ":30", None: ""}.get(match[3], ":45")
        return f"{match[1]} {_SMALL[match[2]]}{minutes}"

    text = _CLOCK_WORDS.sub(at, text)
    text = _OCLOCK.sub(lambda m: str(_SMALL[m[1]]), text)
    return without_lengths(text)


_IN = re.compile(r"\bin (?:about |around )?(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?)\b")


def minutes_from_now(text: str) -> list[float]:
    """How far ahead the text says: "in an hour" is [60], "in 20 mins" is [20]."""
    return [float(n) * (60 if unit.startswith("h") else 1) for n, unit in _IN.findall(digits(text))]


_VOLUME = re.compile(
    r"(?:(?<![\d.])(\d+(?:\.\d+)?)\s*(?:x\s+)?|\b)"
    r"(ml|mls|l|lit(?:re|er)s?|pints?|teaspoons?|tsps?|tablespoons?|tbsps?|cans?|tins?)\b"
)
_ML = {"ml": 1, "l": 1000, **MEASURES, "can": 330, "tin": 330}


def volumes(text: str) -> list[float]:
    """Every volume of drink a text names, in ml: "half a litre" is 500, and a measure with
    no number is one of it ("pint of water" is 568)."""
    found = []
    for count, unit in _VOLUME.findall(digits(text)):
        size = _ML[unit if unit in _ML else unit.removesuffix("s")]
        if count or size > 1 and unit != "l":
            found.append(float(count or 1) * size)
    return found


# "Pint of cider" says how much, as "a pint of cider" does.
_BARE_MEASURE = re.compile(
    r"\b(?:(?:pint|lit(?:re|er)|kilo|can|tin) of|teaspoon|tsp|tablespoon|tbsp)\b", re.IGNORECASE
)


def names_measure(text: str) -> bool:
    return bool(_BARE_MEASURE.search(text))


def standard_size(value: float, text: str) -> bool:
    """Whether value is the size of a standard measure named in the text (568 for a pint)."""
    return any(
        abs(value - size) <= size * 0.02 and re.search(rf"\b{name}s?\b", text.lower())
        for name, size in MEASURES.items()
    )
