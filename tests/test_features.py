import json
import sqlite3

import pandas as pd
import pytest

from pha.demo import make_demo_db
from pha.features import COLUMNS, FEATURE_LABELS, FEATURE_UNITS, build_features
from pha.schema import DDL


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(DDL)
    for day in ("01", "02", "03"):
        conn.execute("""INSERT INTO samples VALUES
            ('heart-rate',?,'beatsPerMinute',?,'0s',70,'bpm',NULL,'test')""",
            (day, f"2026-01-{day}T12:00:00Z"))
    yield conn
    conn.close()


def test_wake_date_and_history(tmp_path):
    path = tmp_path / "demo.db"
    make_demo_db(path, days=10)
    with sqlite3.connect(path) as conn:
        conn.execute("""UPDATE sessions SET summary_json='{"minutesAsleep":468}' WHERE data_type='sleep'""")
        df = build_features(conn, start="2026-01-04")
        last = build_features(conn, "2026-01-14", "2026-01-14")
    assert list(df) == COLUMNS == list(FEATURE_LABELS) == list(FEATURE_UNITS)
    assert df.index.name == "date" and isinstance(df.index, pd.DatetimeIndex)
    assert pd.isna(df.iloc[0].tst_min)
    assert df.iloc[1].tst_min == 468
    assert df.iloc[1].onset_local_clock_min == 660  # sleep.nights counts from noon
    assert not df.iloc[1].short_night
    assert not df.iloc[1].low_wear
    assert last.iloc[0].midpoint_sd_min == 0
    assert pd.notna(last.iloc[0].recovery_score)
    pd.testing.assert_frame_equal(last, df.tail(1), check_dtype=False)


def test_exercise(db):
    metrics = {"activeZoneMinutes": "30", "heartRateZoneDurations": {
        "moderateTime": "1440s", "vigorousTime": "180s"}}
    for start, end, obj in [
        ("01T14:40", "01T15:10", metrics),
        ("01T09:00", "01T09:30", metrics),
        ("02T09:00", "02T09:30", {}),
        ("04T09:00", "04T09:30", metrics),
    ]:
        db.execute("""INSERT INTO sessions VALUES
            ('exercise',?,?,?,'32400s','32400s',NULL,?,NULL,'test')""",
            (start, f"2026-01-{start}:00Z", f"2026-01-{end}:00Z",
             json.dumps({"metricsSummary": obj})))
    df = build_features(db)
    assert df.iloc[0].exercise_min == 60
    assert df.iloc[0].exercise_count == 2
    assert df.iloc[0].azm == 60
    assert df.iloc[0].hr_zone_moderate_min == 48
    assert df.iloc[0].hr_zone_vigorous_min == 6
    assert df.iloc[0].last_exercise_end_clock_min == 10
    assert pd.isna(df.iloc[1].azm)
    assert df.iloc[2].exercise_count == df.iloc[2].exercise_min == df.iloc[2].azm == 0
    assert pd.isna(df.iloc[2].last_exercise_end_clock_min)
    assert df.drop(columns="tz_change").iloc[3].isna().all()
    assert df.iloc[3].tz_change


def test_offsets_and_missing(db):
    for key, kind, field, offset, value in [
        ("a", "steps", "count", "-18000s", 0),
        ("b", "steps", "count", "32400s", 12),
        ("c", "steps", "count", "32400s", 3),
        ("d", "distance", "millimeters", "32400s", 1500000),
        ("e", "active-energy-burned", "kcal", "32400s", 42),
    ]:
        db.execute("""INSERT INTO intervals VALUES
            (?,?,?,'2026-01-01T18:00:00Z','2026-01-01T18:01:00Z',
            ?,'0s',?,NULL,NULL,'test')""", (kind, key, field, offset, value))
    df = build_features(db)
    assert df.steps.tolist()[:2] == [0, 15]
    assert df.iloc[1].distance_km == 1.5
    assert df.iloc[1].active_kcal == 42
    assert pd.isna(df.iloc[2].steps)
    assert df.low_wear.all()
    db.execute("DELETE FROM samples")
    assert build_features(db).drop(columns="tz_change").isna().all().all()


def test_automatic_travel(db):
    from pha import correlate, features

    db.execute("UPDATE samples SET utc_offset='-18000s' WHERE point_key='01'")
    db.execute("UPDATE samples SET utc_offset='-28800s' WHERE point_key!='01'")
    frame = features.build_features(db, end="2026-01-04")
    assert frame.tz_change.iloc[1:3].tolist() == [True, False]
    assert frame.tz_change.iloc[[0, 3]].isna().all()
    assert features.transition(features.offsets(db), "2026-01-02") == "UTC-5時間→UTC-8時間"
    table = correlate.analysis_table(db, exclude_kinds="travel")
    assert table.event_excluded.tolist() == [False, True, True]
    assert correlate.analysis_table(db, start="2026-01-03", exclude_kinds="travel").event_excluded.all()


def test_daily_nap_local_start(db):
    from datetime import date
    from pha import sleep

    db.execute("""INSERT INTO sessions VALUES
        ('sleep','nap','2026-01-01T03:30:00Z','2026-01-01T04:00:00Z',
         '32400s','32400s',NULL,'{"minutesAsleep":24}',NULL,'test')""")
    assert list(sleep.daily_naps(db, date(2026, 1, 1))) == [("12:30", 24)]


def test_travel_day_flagged_when_old_offset_still_dominates():
    import pandas as pd
    from pha import features

    day = pd.Timestamp
    modes = pd.Series({day("2026-01-01"): (-18000,), day("2026-01-02"): (-18000, -28800),
                       day("2026-01-03"): (-28800,)}, dtype=object)
    assert features.changes(modes).tolist() == [None, True, False]
    assert features.transition(modes, "2026-01-02") == "UTC-5時間→UTC-8時間"
    assert features.transition(modes, "2026-01-03") is None
