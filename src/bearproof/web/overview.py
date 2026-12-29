"""What the main view shows, as plain data.

The page code only draws these values. ``overview_data.py`` fills them from the database;
``sample.py`` holds made-up figures that tests use to check the layout.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from bearproof.risk.bands import BAND_NAMES
from bearproof.risk.concentration import ThemeConcentration
from bearproof.web.indicator_table import IndicatorTable

# Limits from the dashboard spec: no list on the main view has more than seven items.
MAX_LIST_ITEMS = 7
MAX_ACTIONS = 3
MAX_KEY_DATES = 3
MAX_BRIEFING_BULLETS = 5

BANDS = BAND_NAMES
RISK_LABELS = ("Lower", "Medium", "High")
SIGNAL_WORDS = ("Calm", "Watch", "Danger", "Off", "No data")


@dataclass(frozen=True)
class RiskBanner:
    score: int
    band: str
    change: int | None  # positive means the risk went up; None when nothing earlier to compare
    reason: str  # one sentence, the biggest driver
    as_of: datetime
    max_age: timedelta
    indicators_available: int
    indicators_total: int
    day: date | None = None  # the day the score belongs to
    change_since: date | None = None  # the day the change is measured from


@dataclass(frozen=True)
class HoldingRow:
    ticker: str
    name: str
    exchange: str
    value: Decimal  # in the base currency
    share_percent: Decimal
    day_change_percent: Decimal | None  # None when no earlier close is known
    risk_label: str | None  # None until risk labels are worked out
    risk_reason: str
    price: Decimal  # last close, in the listing's own currency
    price_currency: str
    price_as_of: datetime
    price_max_age: timedelta
    stop_trigger: Decimal | None = None
    stop_limit: Decimal | None = None  # None with a trigger means a stop market order
    stop_decimals: int = 2  # decimals the stop prices are written with
    stop_note: str = ""  # why there is no suggested stop, when there is none
    stop_is_set: bool | None = False  # the owner's tick; None only when it cannot be known
    # The stop the owner recorded as set at the broker, in the same unit as the price shown.
    set_trigger: Decimal | None = None
    set_limit: Decimal | None = None
    set_on: date | None = None
    # True when the suggestion is the owner's own, higher stop, kept because stops never move down.
    stop_kept: bool = False
    thin_trading: bool = False
    entered_by_hand: bool = False

    @property
    def stop_distance_percent(self) -> Decimal | None:
        """How far the price is above the suggested trigger, in % of the price."""
        if self.stop_trigger is None or self.price <= 0:
            return None
        return (self.price - self.stop_trigger) / self.price * 100


@dataclass(frozen=True)
class KeyDate:
    when: date
    title: str
    why: str


@dataclass(frozen=True)
class SignalTile:
    name: str
    word: str  # one of SIGNAL_WORDS; shown next to the colour, never instead of it
    line: str
    as_of: datetime | None = None
    max_age: timedelta | None = None


@dataclass(frozen=True)
class Source:
    title: str
    url: str


@dataclass(frozen=True)
class BriefingView:
    written_at: datetime
    max_age: timedelta
    bullets: tuple[str, ...]
    sources: tuple[Source, ...]


@dataclass(frozen=True)
class OverviewData:
    is_sample: bool
    base_currency: str
    banner: RiskBanner | None  # None when there is no score to show; see ``no_score_reason``
    actions: tuple[str, ...]
    holdings: tuple[HoldingRow, ...]
    key_dates: tuple[KeyDate, ...]
    tiles: tuple[SignalTile, ...]
    briefing: BriefingView | None
    congress_enabled: bool = False
    no_score_reason: str = ""
    # Holdings left out of the table because they could not be valued, with the reason.
    unvalued: tuple[str, ...] = ()
    rates_as_of: datetime | None = None
    rates_max_age: timedelta | None = None
    # Every indicator with its score and source; None when it could not be built, in which case
    # ``indicators_problem`` says why (or, for sample data, the panel is a placeholder).
    indicators: IndicatorTable | None = None
    indicators_problem: str = ""
    # Share of the portfolio by theme tag; None for sample data.
    concentration: ThemeConcentration | None = None

    def __post_init__(self) -> None:
        if self.banner is not None:
            if self.banner.band not in BANDS:
                raise ValueError(f"Unknown band '{self.banner.band}'")
            if not 0 <= self.banner.score <= 100:
                raise ValueError("The risk score must be between 0 and 100")
        for row in self.holdings:
            if row.risk_label is not None and row.risk_label not in RISK_LABELS:
                raise ValueError(f"Unknown risk label '{row.risk_label}'")
        for tile in self.tiles:
            if tile.word not in SIGNAL_WORDS:
                raise ValueError(f"Unknown signal word '{tile.word}'")
