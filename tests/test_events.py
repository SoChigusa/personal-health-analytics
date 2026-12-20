import argparse
from contextlib import closing
from datetime import timedelta, timezone

import pandas as pd
import pytest

from pha import events, ingest
from pha.config import Paths

DAY = "2026-01-02"


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path, tmp_path / "output")


@pytest.fixture
def db(paths):
    with closing(ingest.connect(paths)) as conn:
        yield conn


def test_existing_database_and_rebuild(paths):
    with closing(ingest.connect(paths)) as conn:
        conn.execute("DROP TABLE events")
    with closing(ingest.connect(paths)) as conn:
        event_id = events.add_event(conn, "alcohol", DAY, "18:15", 1.5,
                                    zone=timezone(timedelta(hours=-8)))
        conn.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
        ingest.ingest_all(paths, conn)
        row = events.list_events(conn, DAY, DAY, "alcohol").iloc[0]
        assert (row.id, row.utc_offset, row.unit) == (event_id, "-28800s", "杯")
        assert events.list_events(conn, end="2026-01-01").empty
        assert events.list_events(conn, kind="travel").empty
        events.remove_event(conn, event_id)
        assert events.list_events(conn).empty
        with pytest.raises(ValueError):
            events.remove_event(conn, event_id)


@pytest.mark.parametrize("kind,kwargs", [
    ("unknown", {}), ("custom", {"note": " "}), ("travel", {"amount": 1}),
    ("stress", {"amount": 0}), ("stress", {"amount": 6}),
    ("alcohol", {"amount": -1}), ("caffeine", {"amount": float("nan")}),
    ("illness", {"time": "24:00"}), ("illness", {"time": "1:00"}),
    ("illness", {"date": "2026-02-29"}), ("travel", {"date": "20260102"}),
])
def test_invalid(db, kind, kwargs):
    with pytest.raises(ValueError):
        events.add_event(db, kind, **({"date": DAY} | kwargs))


def test_daily(db):
    assert events.daily_event_table(db).empty
    events.add_event(db, "caffeine", DAY, "15:30", 80)
    events.add_event(db, "caffeine", DAY, "08:00", 20)
    events.add_event(db, "alcohol", DAY)
    events.add_event(db, "travel", "2026-01-03")
    table = events.daily_event_table(db).set_index("date")
    assert table.loc[DAY, "caffeine_count"] == 2
    assert table.loc[DAY, "caffeine_amount"] == 100
    assert table.loc[DAY, "caffeine_last_clock_min"] == 930
    assert pd.isna(table.loc[DAY, "alcohol_amount"])
    assert pd.isna(table.loc[DAY, "alcohol_last_clock_min"])
    assert table.loc["2026-01-03", "caffeine_count"] == 0
    assert "travel_amount" not in table


def test_csv(db, tmp_path):
    path = tmp_path / "events.csv"
    events.add_event(db, "custom", DAY, note="合成,例\n次行")
    events.add_event(db, "nap_note", DAY, "13:00", 15)
    before = events.list_events(db)
    events.export_events(db, path)
    db.execute("DELETE FROM events")
    assert events.import_events(db, path) == 2
    assert events.import_events(db, path) == 0
    pd.testing.assert_frame_equal(before, events.list_events(db))


def test_cli(paths, monkeypatch, capsys):
    monkeypatch.setattr(events, "get_paths", lambda: paths)
    parser = argparse.ArgumentParser()
    events.register(parser.add_subparsers())

    def run(*args):
        parsed = parser.parse_args(["log", *args])
        return parsed.handler(parsed)

    assert run("kinds") == 0
    capsys.readouterr()
    assert run("add", "caffeine") == 0
    assert run("list", "--days", "1") == 0
    assert "カフェイン" in capsys.readouterr().out
    assert run("list", "--days", "1", "--start", DAY) == 1
    assert run("remove", "1") == 0
    assert run("remove", "1") == 1


def test_replace(db):
    events.add_event(db, "custom", DAY, note="test")
    events.add_event(db, "travel", DAY)
    for amount in (1, 2):
        events.replace_events(db, DAY, {"travel": None, "alcohol": dict(amount=amount)})
    with pytest.raises(ValueError):
        events.replace_events(db, DAY, {"alcohol": None, "stress": dict(amount=9)})
    rows = events.list_events(db)
    assert list(rows.kind) == ["custom", "alcohol"]
    assert rows.amount.iloc[-1] == 2
