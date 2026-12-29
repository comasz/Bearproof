"""Versioned schema migrations.

Each migration is applied once, in order, inside a transaction. Add new migrations to the end of
``MIGRATIONS``; never edit one that has shipped.
"""

from __future__ import annotations

import sqlite3

_HOLDINGS = """
CREATE TABLE holdings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker        TEXT NOT NULL,
    exchange      TEXT NOT NULL,
    currency      TEXT NOT NULL,
    quantity      TEXT,
    avg_cost      TEXT,
    purchase_date TEXT,
    notes         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (ticker, exchange)
);

CREATE TABLE holding_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    holding_id  INTEGER NOT NULL,
    action      TEXT NOT NULL CHECK (action IN ('create', 'update', 'delete')),
    changed_at  TEXT NOT NULL,
    snapshot    TEXT NOT NULL
);
CREATE INDEX idx_holding_history_holding ON holding_history (holding_id, id);
"""

_PRICES = """
CREATE TABLE raw_responses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    source     TEXT NOT NULL,
    request    TEXT NOT NULL,
    status     INTEGER NOT NULL,
    body       TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE INDEX idx_raw_responses_source ON raw_responses (source, id);

CREATE TABLE latest_prices (
    ticker         TEXT NOT NULL,
    exchange       TEXT NOT NULL,
    price          TEXT NOT NULL,
    previous_close TEXT,
    volume         INTEGER,
    as_of          TEXT NOT NULL,
    end_of_day     INTEGER NOT NULL CHECK (end_of_day IN (0, 1)),
    source         TEXT NOT NULL,
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (ticker, exchange)
);
"""

_FX_RATES = """
CREATE TABLE fx_rates (
    currency       TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    pln_per_unit   TEXT NOT NULL,
    table_no       TEXT NOT NULL,
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (currency, effective_date)
);
"""

_COLLECTOR_RUNS = """
CREATE TABLE collector_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    collector   TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    outcome     TEXT NOT NULL CHECK (outcome IN ('ok', 'problem', 'failed')),
    summary     TEXT NOT NULL
);
CREATE INDEX idx_collector_runs_collector ON collector_runs (collector, started_at);
"""

_LOGIN = """
CREATE TABLE login_account (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash     TEXT NOT NULL,
    totp_secret       TEXT NOT NULL,
    totp_last_step    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

CREATE TABLE recovery_codes (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    code_hash TEXT NOT NULL UNIQUE,
    used_at   TEXT
);

CREATE TABLE login_sessions (
    token_hash      TEXT PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('pending', 'full')),
    csrf_token      TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    wrong_codes     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE login_throttle (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    failures     INTEGER NOT NULL,
    locked_until TEXT
);
"""

_INDICATOR_READINGS = """
CREATE TABLE indicator_readings (
    indicator_id   TEXT NOT NULL,
    group_name     TEXT NOT NULL,
    as_of          TEXT NOT NULL,
    value          REAL NOT NULL,
    previous_value REAL,
    score          INTEGER NOT NULL CHECK (score IN (0, 1, 2)),
    note           TEXT NOT NULL,
    source_name    TEXT NOT NULL,
    source_url     TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    PRIMARY KEY (indicator_id, as_of)
);
CREATE INDEX idx_indicator_readings_group ON indicator_readings (group_name, as_of);
"""

_RISK_HISTORY = """
CREATE TABLE risk_score_days (
    score_date             TEXT PRIMARY KEY,
    total                  REAL,
    shown_total            INTEGER,
    band                   TEXT,
    available              INTEGER NOT NULL,
    expected               INTEGER NOT NULL,
    covered_weight_percent REAL NOT NULL,
    unavailable_reason     TEXT,
    computed_at            TEXT NOT NULL,
    CHECK ((total IS NULL) = (shown_total IS NULL)),
    CHECK ((total IS NULL) = (band IS NULL)),
    CHECK ((total IS NULL) = (unavailable_reason IS NOT NULL))
);

CREATE TABLE risk_group_days (
    score_date   TEXT NOT NULL REFERENCES risk_score_days (score_date) ON DELETE CASCADE,
    group_name   TEXT NOT NULL,
    position     INTEGER NOT NULL,
    weight       REAL NOT NULL,
    points       REAL NOT NULL,
    shown_points INTEGER,
    average      REAL,
    available    INTEGER NOT NULL,
    expected     INTEGER NOT NULL,
    PRIMARY KEY (score_date, group_name)
);
CREATE INDEX idx_risk_group_days_group ON risk_group_days (group_name, score_date);
"""

_DAY_LOW = """
ALTER TABLE latest_prices ADD COLUMN day_low TEXT;
"""

_DAILY_BARS = """
CREATE TABLE daily_bars (
    ticker      TEXT NOT NULL,
    exchange    TEXT NOT NULL,
    day         TEXT NOT NULL,
    high        TEXT NOT NULL,
    low         TEXT NOT NULL,
    close       TEXT NOT NULL,
    volume      INTEGER CHECK (volume IS NULL OR volume >= 0),
    source      TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (ticker, exchange, day)
);

CREATE TABLE market_closes (
    series      TEXT NOT NULL,
    day         TEXT NOT NULL,
    close       TEXT NOT NULL,
    source      TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (series, day)
);
"""

_HOLDING_THEMES = """
CREATE TABLE holding_themes (
    holding_id INTEGER NOT NULL REFERENCES holdings (id) ON DELETE CASCADE,
    tag        TEXT NOT NULL,
    position   INTEGER NOT NULL,
    PRIMARY KEY (holding_id, tag)
);
"""

_HOLDING_STOPS = """
CREATE TABLE holding_stops (
    holding_id  INTEGER PRIMARY KEY REFERENCES holdings (id) ON DELETE CASCADE,
    trigger     TEXT NOT NULL,
    limit_price TEXT,
    set_on      TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
"""

MIGRATIONS: tuple[tuple[int, str], ...] = (
    (1, _HOLDINGS),
    (2, _PRICES),
    (3, _FX_RATES),
    (4, _COLLECTOR_RUNS),
    (5, _LOGIN),
    (6, _INDICATOR_READINGS),
    (7, _RISK_HISTORY),
    (8, _DAY_LOW),
    (9, _DAILY_BARS),
    (10, _HOLDING_THEMES),
    (11, _HOLDING_STOPS),
)


def current_version(conn: sqlite3.Connection) -> int:
    """Highest applied migration number, or 0 for a new database."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if not exists:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    return int(row[0] or 0)


def migrate(conn: sqlite3.Connection) -> int:
    """Apply any pending migrations and return the resulting version."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    version = current_version(conn)
    for number, script in MIGRATIONS:
        if number <= version:
            continue
        try:
            conn.executescript("BEGIN;\n" + script)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) "
                "VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))",
                (number,),
            )
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
        version = number
    return version
