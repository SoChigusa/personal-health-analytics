"""Normalized SQLite schema shared by ingest (writer) and plotting (reader).

All tables are in long format: one row per (data point, measured field).
Times are stored as ISO 8601 strings in UTC (suffix "Z"); the UTC offset that
the API reported for the measurement is kept separately (e.g. "32400s"), so
local time can be reconstructed. Missing values are absent rows, never 0.

`point_key` identifies a data point within a data type. It is the API's
`name` with a nonempty ID, otherwise SHA-256 of canonical JSON containing
the type, dataSource and sample instant, interval endpoints, daily date or
session start. Measurement values and offsets are excluded.
Re-ingesting the same raw files must be idempotent (INSERT OR REPLACE on the
primary keys below).
"""

SCHEMA_VERSION = 4

# The two largest tables (one row per heart-rate sample or step interval) refer to
# the data source and the raw fetch by number instead of repeating the text in every
# row; see `sources` and `fetches`. Version 4 introduced this; version 3 stored the text.
SAMPLES = """CREATE TABLE IF NOT EXISTS {name} (
    data_type   TEXT NOT NULL,
    point_key   TEXT NOT NULL,
    field       TEXT NOT NULL,   -- e.g. beatsPerMinute, rootMeanSquareOfSuccessiveDifferencesMilliseconds
    time_utc    TEXT NOT NULL,
    utc_offset  TEXT,
    value       REAL NOT NULL,
    unit        TEXT,            -- e.g. bpm, ms, %, breaths/min
    source_id   INTEGER,         -- sources.id: DataPoint.dataSource as JSON, verbatim
    fetch_no    INTEGER NOT NULL, -- fetches.id: the raw fetch directory
    PRIMARY KEY (data_type, point_key, field)
)"""
INTERVALS = """CREATE TABLE IF NOT EXISTS {name} (
    data_type    TEXT NOT NULL,
    point_key    TEXT NOT NULL,
    field        TEXT NOT NULL,  -- e.g. count, millimeters, kcal
    start_utc    TEXT NOT NULL,
    end_utc      TEXT NOT NULL,
    start_offset TEXT,
    end_offset   TEXT,
    value        REAL NOT NULL,
    unit         TEXT,
    source_id    INTEGER,
    fetch_no     INTEGER NOT NULL,
    PRIMARY KEY (data_type, point_key, field)
)"""

DDL = """
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY,
    rule_id TEXT NOT NULL,
    created_date TEXT NOT NULL,
    text TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','accepted','dismissed','done')),
    rating INTEGER CHECK(rating IN (-1,0,1)),
    user_note TEXT,
    updated_utc TEXT NOT NULL,
    dismissed_date TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_suggestion ON suggestions(rule_id)
    WHERE status IN ('new','accepted');

CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    hypothesis TEXT,
    intervention TEXT NOT NULL,
    outcome TEXT NOT NULL,
    lag INTEGER NOT NULL CHECK(lag IN (0,1)),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    baseline_days INTEGER NOT NULL DEFAULT 14 CHECK(baseline_days > 0),
    status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned','running','finished','cancelled')),
    result_json TEXT,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    date TEXT NOT NULL,
    time TEXT,
    utc_offset TEXT,
    amount REAL,
    unit TEXT,
    note TEXT,
    created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_daily_rollups (
    data_type TEXT NOT NULL,
    date TEXT NOT NULL,
    field TEXT NOT NULL,
    value REAL NOT NULL,
    fetch_id TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL,
    PRIMARY KEY (data_type, date, field)
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
    data_type TEXT PRIMARY KEY,
    last_success_end_utc TEXT,
    last_run_utc TEXT NOT NULL,
    last_fetch_id TEXT,
    last_status TEXT NOT NULL,
    last_error TEXT
);

-- Instantaneous measurements (kind = sample): heart-rate, heart-rate-variability,
-- oxygen-saturation, respiratory-rate-sleep-summary.
""" + SAMPLES.format(name="samples") + """;

CREATE INDEX IF NOT EXISTS samples_type_time ON samples(data_type, time_utc, utc_offset);

-- Values over an observation interval (kind = interval): steps, distance,
-- active-energy-burned.
""" + INTERVALS.format(name="intervals") + """;

CREATE TABLE IF NOT EXISTS sources (id INTEGER PRIMARY KEY, json TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS fetches (id INTEGER PRIMARY KEY, fetch_id TEXT NOT NULL UNIQUE);

-- Per-day values (kind = daily): daily-resting-heart-rate,
-- daily-heart-rate-variability, daily-oxygen-saturation,
-- daily-respiratory-rate, daily-sleep-temperature-derivations.
CREATE TABLE IF NOT EXISTS daily (
    data_type   TEXT NOT NULL,
    point_key   TEXT NOT NULL,
    field       TEXT NOT NULL,
    date        TEXT NOT NULL,   -- YYYY-MM-DD (civil date as given by the API)
    value       REAL NOT NULL,
    unit        TEXT,
    source_json TEXT,
    fetch_id    TEXT NOT NULL,
    PRIMARY KEY (data_type, point_key, field)
);

-- Sessions (kind = session): sleep, exercise. One row per session.
CREATE TABLE IF NOT EXISTS sessions (
    data_type    TEXT NOT NULL,  -- sleep | exercise
    point_key    TEXT NOT NULL,
    start_utc    TEXT NOT NULL,
    end_utc      TEXT NOT NULL,
    start_offset TEXT,
    end_offset   TEXT,
    label        TEXT,           -- exercise: exerciseType; sleep: "main" / "nap" from metadata.mainSleep
    summary_json TEXT,           -- the type-specific summary object, verbatim JSON
    source_json  TEXT,
    fetch_id     TEXT NOT NULL,
    PRIMARY KEY (data_type, point_key)
);

CREATE TABLE IF NOT EXISTS sleep_metadata (
    point_key TEXT PRIMARY KEY, sleep_type TEXT, main_sleep INTEGER,
    nap INTEGER, processed INTEGER, stages_status TEXT, manually_edited INTEGER,
    create_time TEXT, update_time TEXT
);

CREATE TABLE IF NOT EXISTS sleep_short_awakenings (
    point_key TEXT NOT NULL, seq INTEGER NOT NULL,
    start_utc TEXT NOT NULL, end_utc TEXT NOT NULL,
    start_offset TEXT, end_offset TEXT, PRIMARY KEY(point_key, seq)
);

-- Sleep stage segments, one row per stage interval of a sleep session.
CREATE TABLE IF NOT EXISTS sleep_stages (
    point_key    TEXT NOT NULL,  -- sessions.point_key of the sleep session
    seq          INTEGER NOT NULL,
    stage        TEXT NOT NULL,  -- API enum as given, e.g. LIGHT, DEEP, REM, AWAKE
    start_utc    TEXT NOT NULL,
    end_utc      TEXT NOT NULL,
    start_offset TEXT,
    end_offset   TEXT,
    PRIMARY KEY (point_key, seq)
);

-- Which raw fetch directories have been ingested.
CREATE TABLE IF NOT EXISTS ingested_fetches (
    data_type   TEXT NOT NULL,
    fetch_id    TEXT NOT NULL,
    ingested_at_utc TEXT NOT NULL,
    n_points    INTEGER NOT NULL,
    PRIMARY KEY (data_type, fetch_id)
);
"""

DB_FILENAME = "health.sqlite3"
