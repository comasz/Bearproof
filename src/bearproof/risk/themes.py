"""Theme tags: short labels on a holding such as "semiconductors", "crypto-linked" or "broad index".

Tags let the dashboard show how much of the portfolio sits in one theme and choose the limit
buffer of a stop. They are typed by the owner, so this module cleans them up: the same theme
written two ways ("Broad Index", "broad  index") becomes one tag.
"""

from __future__ import annotations

import re

MAX_TAG_LENGTH = 40
# The most tags a holding can ever carry; ``themes.max_tags_per_holding`` can only lower it.
HARD_MAX_TAGS = 20

_SEPARATORS = re.compile(r"[;,]")
_SPACES = re.compile(r"[\s_]+")


class ThemeError(ValueError):
    """A tag the owner typed cannot be used. The message says what to change."""


def normalise_tag(raw: str) -> str:
    """Lower-case, single-spaced form of a tag; raises ``ThemeError`` when it cannot be used."""
    tag = _SPACES.sub(" ", raw.strip()).lower()
    if not tag:
        raise ThemeError("A theme tag cannot be empty. Use a short word such as defence.")
    if len(tag) > MAX_TAG_LENGTH:
        raise ThemeError(
            f"The theme tag {raw.strip()[:20]!r}... is longer than {MAX_TAG_LENGTH} characters. "
            "Use a short label."
        )
    odd = sorted({c for c in tag if not (c.isalnum() or c in " -")})
    if odd:
        raise ThemeError(
            f"The theme tag {tag!r} has the character {odd[0]!r}. "
            "Use letters, digits, spaces and hyphens only."
        )
    return tag


def normalise_tags(raw: list[str] | tuple[str, ...], max_tags: int) -> tuple[str, ...]:
    """Clean a list of tags: repeated ones are dropped, the order of first use is kept."""
    tags: list[str] = []
    for item in raw:
        tag = normalise_tag(item)
        if tag not in tags:
            tags.append(tag)
    if len(tags) > max_tags:
        raise ThemeError(
            f"That is {len(tags)} theme tags; keep at most {max_tags} so the concentration "
            "figures stay meaningful."
        )
    return tuple(tags)


def parse_tags(text: str, max_tags: int) -> tuple[str, ...]:
    """Tags typed in one cell or box, separated by commas or semicolons. Blank means none."""
    pieces = [piece for piece in _SEPARATORS.split(text) if piece.strip()]
    return normalise_tags(pieces, max_tags)
