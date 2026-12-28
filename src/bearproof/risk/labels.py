"""The risk label of one holding: Lower, Medium or High, with a one-line reason.

The rules follow the dashboard spec and every level is a setting (``[labels]``):

* **High**: a beta above ``high_beta_above`` (it moves much more than the market), or a
  speculative tag such as ``crypto-linked``, or a share of the portfolio above
  ``high_share_percent``. A broad index or country fund is left out of the size rule by default,
  because it is already spread over many companies.
* **Lower**: a broad index or country fund whose beta is known and at most ``lower_beta_up_to``.
* **Medium**: everything else: a beta from ``medium_beta_from`` upwards, a single sector or
  theme, a holding with no theme tags (assumed to be one company or sector), or a broad fund
  whose beta is not known yet.

A figure that is missing never makes a holding look safer. Without a beta, a broad fund cannot be
confirmed as Lower, so it is Medium and says why. The rules are pure: they take the figures and
return a label, and fetch or save nothing. The reason is plain words for a private investor; when
several High rules apply, the reason lists all of them, the beta one first.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from bearproof.risk.stops import StopKind
from bearproof.settings import LabelSettings, ThemeSettings


class RiskLevel(StrEnum):
    LOWER = "Lower"
    MEDIUM = "Medium"
    HIGH = "High"


@dataclass(frozen=True)
class RiskLabel:
    level: RiskLevel
    reasons: tuple[str, ...]  # at least one, most important first

    @property
    def reason(self) -> str:
        """The reasons on one line."""
        return "; ".join(self.reasons)


def _dec(value: float) -> Decimal:
    return Decimal(str(value))


def _times(beta: Decimal) -> str:
    return f"about {beta:.1f} times as much as the market"


def _names(tags: Iterable[str]) -> str:
    return ", ".join(tags)


def label_holding(
    kind: StopKind | None,
    tags: tuple[str, ...],
    beta: Decimal | None,
    share_percent: Decimal | None,
    themes: ThemeSettings,
    labels: LabelSettings,
) -> RiskLabel:
    """The label for a holding.

    ``kind`` is what its theme tags imply (``kind_for_tags``; ``None`` for no tags), ``beta`` is
    ``None`` when it could not be worked out, and ``share_percent`` is the holding's share of the
    valued portfolio (``None`` when unknown, which leaves the size rule out).
    """
    broad = kind is StopKind.BROAD
    speculative_tags = [t for t in tags if t in themes.speculative_tags]

    high: list[str] = []
    if beta is not None and beta > _dec(labels.high_beta_above):
        high.append(f"Moves {_times(beta)}")
    if kind is StopKind.SPECULATIVE:
        shown = _names(speculative_tags) or "speculative"
        high.append(f"Tagged {shown}, which can swing sharply")
    exempt = broad and labels.broad_funds_exempt_from_size
    if share_percent is not None and not exempt and share_percent > _dec(labels.high_share_percent):
        high.append(
            f"Makes up {share_percent:.1f}% of your portfolio, so a fall here is felt strongly"
        )
    if high:
        return RiskLabel(RiskLevel.HIGH, tuple(high))

    if broad:
        if beta is None:
            return RiskLabel(
                RiskLevel.MEDIUM,
                (
                    "Spread across many companies, but how much it moves compared with the "
                    "market is not known yet, so it is not rated Lower",
                ),
            )
        if beta <= _dec(labels.lower_beta_up_to):
            return RiskLabel(
                RiskLevel.LOWER,
                ("Spread across many companies, and it has not moved much more than the market",),
            )
        return RiskLabel(
            RiskLevel.MEDIUM,
            (f"Spread across many companies, but it has moved {_times(beta)}",),
        )

    medium: list[str] = []
    if beta is not None and beta >= _dec(labels.medium_beta_from):
        medium.append(f"Moves {_times(beta)}")
    if kind is None:
        medium.append(
            "Has no theme tags, so it is treated as one company or sector that can fall on its own"
        )
    else:
        medium.append(
            f"Concentrated in {_names(tags)}, so it can fall with that part of the market"
        )
    return RiskLabel(RiskLevel.MEDIUM, tuple(medium))
