"""How much of the portfolio sits in each theme, and which kind of stop a holding's tags imply.

Theme tags are typed by the owner (see ``bearproof.risk.themes``). Two things come from them:

* the kind of holding, which decides the limit buffer of a stop (``kind_for_tags``), and
* the concentration by theme: the share of the portfolio value carrying each tag.

A holding with several tags counts in full under each of them, so the shares of different
themes can add up to more than 100%. Only holdings that could be valued count, and the share
is of the value of those holdings, so a holding without a price never skews the figures.
Nothing here fetches or saves anything.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from bearproof.risk.stops import StopKind
from bearproof.settings import ThemeSettings
from bearproof.valuation import HoldingValue

_HUNDRED = Decimal(100)


def kind_for_tags(tags: Iterable[str], themes: ThemeSettings) -> StopKind | None:
    """The stop kind the tags imply, or ``None`` when the holding has no tags.

    A speculative tag wins (the widest buffer is the safe side when tags disagree), then a
    broad tag; any other tags mean a sector fund or a single stock.
    """
    found = set(tags)
    if not found:
        return None
    if found & set(themes.speculative_tags):
        return StopKind.SPECULATIVE
    if found & set(themes.broad_tags):
        return StopKind.BROAD
    return StopKind.SECTOR


@dataclass(frozen=True)
class ThemeShare:
    theme: str
    value: Decimal  # in the base currency
    share_percent: Decimal
    tickers: tuple[str, ...]
    # True when the share reaches the warning level and the theme is not a broad-fund tag.
    concentrated: bool


@dataclass(frozen=True)
class ThemeConcentration:
    total: Decimal  # value of the valued holdings, in the base currency
    themes: tuple[ThemeShare, ...]  # largest share first
    untagged: tuple[str, ...]  # tickers of valued holdings without any tag
    untagged_share_percent: Decimal

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(
            f"{share.theme.capitalize()} makes up {share.share_percent:.0f}% of your portfolio "
            f"({', '.join(share.tickers)}). Holdings in one theme tend to fall together."
            for share in self.themes
            if share.concentrated
        )

    @property
    def overlaps(self) -> bool:
        """True when some holding carries two or more tags, so shares can add up past 100%."""
        return sum(len(s.tickers) for s in self.themes) > len(
            {t for s in self.themes for t in s.tickers}
        )


def theme_concentration(
    holdings: Iterable[HoldingValue],
    tags_by_holding: Mapping[int, tuple[str, ...]],
    themes: ThemeSettings,
) -> ThemeConcentration:
    """Share of the valued portfolio under each tag. Holdings without a value are left out."""
    valued = [h for h in holdings if h.value_base is not None and h.holding.id is not None]
    total = sum((h.value_base for h in valued if h.value_base is not None), Decimal(0))
    values: dict[str, Decimal] = {}
    members: dict[str, list[str]] = {}
    untagged: list[str] = []
    untagged_value = Decimal(0)
    for item in valued:
        value = item.value_base or Decimal(0)
        tags = tags_by_holding.get(item.holding.id or 0, ())
        if not tags:
            untagged.append(item.holding.ticker)
            untagged_value += value
        for tag in tags:
            values[tag] = values.get(tag, Decimal(0)) + value
            members.setdefault(tag, []).append(item.holding.ticker)

    def share(value: Decimal) -> Decimal:
        return value / total * _HUNDRED if total > 0 else Decimal(0)

    warn = Decimal(str(themes.concentration_warn_percent))
    shares = [
        ThemeShare(
            theme=tag,
            value=value,
            share_percent=share(value),
            tickers=tuple(sorted(members[tag])),
            concentrated=share(value) >= warn and tag not in themes.broad_tags,
        )
        for tag, value in values.items()
    ]
    shares.sort(key=lambda s: (-s.share_percent, s.theme))
    return ThemeConcentration(
        total=total,
        themes=tuple(shares),
        untagged=tuple(sorted(untagged)),
        untagged_share_percent=share(untagged_value),
    )
