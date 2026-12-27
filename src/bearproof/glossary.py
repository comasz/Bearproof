"""Shared glossary. Every jargon term shown on screen takes its definition from here."""

from __future__ import annotations

import re

_TERMS: dict[str, str] = {
    "13f": (
        "A quarterly report in which large investment firms in the US list the shares "
        "they hold. It is filed up to 45 days after the quarter ends, so it shows the past."
    ),
    "beta": (
        "How much a stock tends to move when the whole market moves. "
        "A beta of 1.5 means it has usually moved about 50% more than the market."
    ),
    "concentration": (
        "How much of your money sits in one theme, company or country. The higher it is, "
        "the more a single bad event can hurt the whole portfolio."
    ),
    "hedge": (
        "An investment held to cushion losses elsewhere in your portfolio, "
        "for example gold or a fund that rises when the market falls."
    ),
    "put/call ratio": (
        "Compares how many bets on falling prices (puts) with bets on rising prices (calls) "
        "are being made. A high ratio means investors are nervous."
    ),
    "breadth": (
        "How many stocks are rising together. When only a few big names rise "
        "while most fall, the market is narrow and easier to knock over."
    ),
    "limit price": (
        "The lowest price you will accept when a stop order is triggered. "
        "If the market falls past it, the order may not be filled at all."
    ),
    "spread": (
        "The gap between two prices or rates. For shares it is the gap between "
        "the buying price and the selling price; for bonds it is the extra yield over a safer bond."
    ),
    "stop": (
        "A standing instruction to your broker to sell if the price falls to a chosen level, "
        "so a loss stays limited."
    ),
    "thin trading": (
        "Few shares change hands each day, so a sale may be hard to make at the price you see "
        "and the gap between buying and selling prices can be wide."
    ),
    "daily range": (
        "The gap between a day's highest and lowest price, shown as a percent of the close. "
        "A wide range means the price swings a lot within one day."
    ),
    "t-bill": (
        "A short-term loan to the government that is repaid within a year. "
        "It is among the safest places to hold cash."
    ),
    "trigger": ("The price at which a stop order wakes up and is sent to the market."),
    "vix": (
        "A number that shows how much price swing US investors are bracing for over the next "
        "month. It rises when they are afraid."
    ),
    "volatility": (
        "How much and how fast prices move. High volatility means bigger swings up and down."
    ),
    "yield": (
        "The income an investment pays each year as a percentage of its price. "
        "For a bond it is the return you get if you hold it until it is repaid."
    ),
}

_ALIASES: dict[str, str] = {
    "13-f": "13f",
    "put-call ratio": "put/call ratio",
    "put call ratio": "put/call ratio",
    "tbill": "t-bill",
    "treasury bill": "t-bill",
    "stop order": "stop",
    "stop trigger": "trigger",
    "limit": "limit price",
    "market breadth": "breadth",
    "thinly traded": "thin trading",
    "average daily range": "daily range",
}


def _key(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip().lower())


def canonical_term(term: str) -> str | None:
    """Return the glossary key for ``term`` (case-insensitive, aliases allowed), or None."""
    key = _key(term)
    key = _ALIASES.get(key, key)
    return key if key in _TERMS else None


def define(term: str) -> str:
    """Return the plain-language definition of ``term``.

    Raises ``KeyError`` with a readable message when the term is not in the glossary,
    so a missing definition is caught in tests rather than shown as an empty hover.
    """
    key = canonical_term(term)
    if key is None:
        raise KeyError(f"'{term}' is not in the glossary yet")
    return _TERMS[key]


def terms() -> list[str]:
    """All glossary terms, sorted."""
    return sorted(_TERMS)


def aliases() -> dict[str, str]:
    """Alternative spellings mapped to their glossary key."""
    return dict(_ALIASES)
