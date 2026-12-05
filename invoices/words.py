"""Amount-in-words for printed invoices (display-only helper).

British-style wording matching the reference invoice:
18493853.26 -> "Eighteen million four hundred and ninety-three thousand
eight hundred and fifty-three and twenty-six paise only."
Pure Decimal string handling — never a float, never touches stored values.
"""

from decimal import Decimal, ROUND_HALF_UP

_ONES = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen",
)
_TENS = (
    "", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
    "eighty", "ninety",
)
_SCALES = (
    "", "thousand", "million", "billion", "trillion",
)


def _two_digits(value):
    """0-99 as words (no leading 'and')."""
    if value < 20:
        return _ONES[value]
    tens, ones = divmod(value, 10)
    if ones:
        return f"{_TENS[tens]}-{_ONES[ones]}"
    return _TENS[tens]


def _three_digits(value):
    """0-999 as words, British style ('one hundred and five')."""
    hundreds, rest = divmod(value, 100)
    parts = []
    if hundreds:
        parts.append(f"{_ONES[hundreds]} hundred")
    if rest:
        parts.append("and " if hundreds else "")
        parts.append(_two_digits(rest))
    text = " ".join(p for p in parts if p)
    # Collapse the "and " joiner's trailing space before the number.
    return text.replace("and  ", "and ")


def _group_words(value):
    """Non-negative int as words with million/thousand scales."""
    if value == 0:
        return "zero"
    chunks = []
    while value:
        chunks.append(value % 1000)
        value //= 1000
    words = []
    for scale_index in range(len(chunks) - 1, -1, -1):
        chunk = chunks[scale_index]
        if not chunk:
            continue
        # British style: "fifty-nine thousand AND one" — the trailing group
        # under one hundred is joined with "and" when bigger groups exist.
        if words and scale_index == 0 and chunk < 100:
            words.append("and")
        words.append(_three_digits(chunk))
        if _SCALES[scale_index]:
            words.append(_SCALES[scale_index])
    return " ".join(words)


def amount_in_words(value, currency="rupees", subunit="paise"):
    """Render a Decimal amount as words ending in 'only.' exactly like the
    reference invoice. Rounds HALF UP to two places for display; the stored
    value is never altered. Amounts beyond trillion are not worded (returns
    the grouped figure) — no real invoice reaches that."""
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value or 0))
    except Exception:
        return ""
    if not number.is_finite():
        return ""
    if number < 0:
        return f"Minus {amount_in_words(-number, currency, subunit)}"
    if number >= Decimal("1e15"):
        return f"{number:,.2f}"
    number = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    whole, frac = divmod(int(number * 100), 100)
    # The reference wording states the value without the currency noun
    # ("Eighteen million ... and twenty-six paise only.").
    parts = [_group_words(whole).capitalize()]
    if frac:
        parts.append("and")
        parts.append(_two_digits(frac))
        parts.append(subunit)
    parts.append("only.")
    return " ".join(parts)
