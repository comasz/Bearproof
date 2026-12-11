"""Marks glossary terms in a piece of text so the page can show their definitions.

There is no script on the page (the content policy forbids it), so a definition is a hidden
element that a stylesheet reveals when the term is hovered, tapped or focused.
"""

from __future__ import annotations

import re
from functools import lru_cache
from html import escape

from bearproof import glossary


@lru_cache(maxsize=1)
def _pattern() -> re.Pattern[str]:
    words = sorted({*glossary.terms(), *glossary.aliases()}, key=len, reverse=True)
    alternatives = "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in words)
    # A term may end in a plural "s" and must not sit inside a longer word.
    return re.compile(rf"(?<![\w/-])({alternatives})s?(?![\w/-])", re.IGNORECASE)


def term_html(shown: str, key: str) -> str:
    """One term with its definition, ready to place in a page."""
    return (
        f'<span class="term" tabindex="0">{escape(shown)}'
        f'<span class="def" role="tooltip">{escape(glossary.define(key))}</span></span>'
    )


def mark_terms(text: str) -> str:
    """Escape ``text`` and wrap the first use of each glossary term in a definition."""
    seen: set[str] = set()
    out: list[str] = []
    last = 0
    for match in _pattern().finditer(text):
        key = glossary.canonical_term(match.group(1))
        if key is None or key in seen:
            continue
        seen.add(key)
        out.append(escape(text[last : match.start()]))
        out.append(term_html(match.group(0), key))
        last = match.end()
    out.append(escape(text[last:]))
    return "".join(out)
