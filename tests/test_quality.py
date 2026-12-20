import sqlite3
from datetime import date
from unittest.mock import Mock

import pandas as pd
import pytest

from pha import cli, quality as q
from pha.api import HealthClient
from pha.schema import DDL


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(DDL)
    yield conn
    conn.close()


def test_local(db):
    for i, (stamp, offset) in enumerate([
        ("01T22:55:00", "3600s"), ("01T22:55:30", "3600s"),
        ("01T23:10:30", "3600s"), ("02T00:10:30", "0s"),
        ("02T00:40:30", "0s"),
    ]):
        db.execute("""INSERT INTO samples VALUES
            ('heart-rate',?,'beatsPerMinute',?,?,60,'bpm',NULL,'x')""",
                   (i, f"2026-01-{stamp}Z", offset))
    wear = q.wear_by_day(db)
    assert wear.wear_minutes.tolist() == [1, 3]
    assert wear.n_samples.tolist() == [2, 3]
    assert q.gaps(db).minutes.tolist() == [60, 30]
    assert q.gaps(db, min_gap_minutes=14).iloc[0].end_local.day == 2
    assert q.summary(db)["days"] == 2
    figures = q.quality_figures(db)
    assert len(figures) == 4
    assert list(figures["gaps"].data[0].x) == [1, 0.5]
    db.execute("DELETE FROM samples WHERE point_key='2'")
    trace = q.quality_figures(db)["gaps"].data[0]
    assert list(trace.y)[:2] == ["2026-01-01", "2026-01-02"]


def test_missing(db):
    db.execute("""INSERT INTO sessions VALUES ('sleep','s','2026-01-01T22:00:00Z',
        '2026-01-01T23:00:00Z','3600s','3600s','main','{"minutesAsleep":"50"}',NULL,'x')""")
    for field in ["averagePercentage", "lowerBoundPercentage"]:
        db.execute("""INSERT INTO daily VALUES ('daily-oxygen-saturation','p',?,
                    '2026-01-02',0,'%',NULL,'x')""", (field,))
    counts = q.presence_by_day(db)
    assert counts.loc["2026-01-02", "daily-oxygen-saturation"] == 1
    assert pd.isna(counts.loc["2026-01-01", "daily-oxygen-saturation"])
    note = q.daily_metric_notes(db).iloc[-1]
    assert note.main_sleep_minutes == 50
    assert "daily-oxygen-saturation" not in note.missing_types


def test_check(db):
    for d, value in enumerate([0, 1001, 2, 3], 1):
        stamp = f"2026-01-0{d}T23:30:00Z"
        db.execute("""INSERT INTO intervals VALUES ('steps',?,'count',?,?,
                   '3600s','3600s',?,'steps',NULL,'x')""", (d, stamp, stamp, value))
    for d, value in enumerate([3, 0, 1000, 1], 1):
        db.execute("INSERT INTO api_daily_rollups VALUES ('steps',?,'countSum',?,'x','now')",
                   (f"2026-01-0{d}", value))
    result = q.rollup_check(db)
    assert result.status.tolist() == ["DB なし", "一致", "一致", "差あり", "API 集計なし"]
    assert result.diff_pct.iloc[3] == 100
    assert q.summary(db)["mismatches"] == 1


def test_pages():
    session = Mock()
    responses = [Mock(status_code=n, headers={}) for n in [401, 429, 200, 200]]
    responses[2].json.return_value = {"nextPageToken": "more"}
    responses[3].json.return_value = {}
    session.post.side_effect = responses
    client = HealthClient(lambda: "fake", session, sleep=Mock())
    pages = list(client.daily_roll_up("steps", date(2026,1,1), date(2026,1,3), 2, "source"))
    assert len(pages) == 2
    assert pages[0].request_url.endswith("/users/me/dataTypes/steps/dataPoints:dailyRollUp")
    assert pages[0].params == dict(windowSizeDays=2, dataSourceFamily="source", range={
        "start": {"date": dict(year=2026, month=1, day=1)},
        "end": {"date": dict(year=2026, month=1, day=3)}})
    assert session.post.call_args.kwargs["json"] == {**pages[0].params, "pageToken": "more"}


def test_report(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path))
    assert cli.main(["quality"]) == 0
    index, = tmp_path.glob("quality-*/index.html")
    assert index.read_text().count("plotly.min.js") == 1
    assert index.with_name("plotly.min.js").exists()


def test_shared_minutes(db):
    from datetime import datetime
    from pha import sleep, wear

    for i, stamp in enumerate(["23:59:00Z", "23:59:59.999999+00:00", "23:58:30.1Z"]):
        db.execute("""INSERT INTO samples VALUES
            ('heart-rate',?,'beatsPerMinute',?,'60s',60,'bpm',NULL,'x')""",
                   (i, "2026-01-01T" + stamp))
    days = wear.minutes(db)
    daily = q.wear_by_day(db, by_day=days)
    assert daily.date.tolist() == ["2026-01-01", "2026-01-02"]
    assert daily.wear_minutes.tolist() == [1, 1]
    assert daily.n_samples.tolist() == [1, 2]
    start = datetime.fromisoformat("2026-01-01T23:59:00Z")
    end = datetime.fromisoformat("2026-01-02T00:00:00Z")
    assert sleep._wear(db, start, end) == {int(start.timestamp() // 60)}
