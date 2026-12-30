import argparse
import json
import sqlite3
import shutil
from contextlib import closing
from pathlib import Path

import pytest

from pha import ingest
from pha.config import Paths
from pha.fetch import DEFAULT_TYPES
from pha.schema import SCHEMA_VERSION


@pytest.fixture
def paths(tmp_path):
    # All raw responses, identifiers and acquisition records are synthetic.
    paths = Paths(tmp_path, tmp_path / "output")
    shutil.copytree(Path(__file__).parent / "fixtures/raw", paths.raw_dir)
    return paths


@pytest.fixture
def db(paths):
    with closing(ingest.connect(paths)) as conn:
        yield conn


def archive(paths, kind, points, status="complete"):
    dest = paths.raw_dir / kind / "later"
    dest.mkdir(parents=True)
    manifest = dict(status=status, started_at_utc="2026-02-01T00:00:00Z",
                    pages=[{"file": "page-0001.json"}])
    (dest / "manifest.json").write_text(json.dumps(manifest))
    (dest / "page-0001.json").write_text(json.dumps(dict(dataPoints=points)))


def test_measurements(paths, db):
    counts = ingest.ingest_all(paths, db)
    assert counts == {**dict.fromkeys(DEFAULT_TYPES, 1), "heart-rate": 2, "skipped": 0}
    assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == (str(SCHEMA_VERSION),)
    rows = db.execute("SELECT time_utc,utc_offset,value,unit,s.json,length(point_key) "
                      "FROM samples LEFT JOIN sources s ON s.id=source_id "
                      "WHERE data_type='heart-rate' ORDER BY time_utc").fetchall()
    assert rows[0] == ("2025-12-31T23:59:59.123Z", None, 61, "bpm", None, 24)
    assert rows[1][:4] == ("2026-01-01T00:00:00Z", "32400s", 65, "bpm")
    assert json.loads(rows[1][4])["device"]["displayName"] == "Synthetic"
    fields = dict(db.execute("SELECT field,unit FROM samples"))
    assert len(fields) == 8
    assert fields["fullSleepStats.breathsPerMinute"] == "breaths/min"
    assert fields["standardDeviationMilliseconds"] == "ms"
    assert fields["percentage"] == "%"
    assert set(db.execute("SELECT field,value,unit FROM intervals")) == {
        ("count", 0, "steps"), ("millimeters", 1250, "mm"), ("kcal", 12.5, "kcal")}
    assert db.execute("SELECT DISTINCT start_utc,end_utc,start_offset,end_offset FROM intervals").fetchall() == [
        ("2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", "32400s", "32400s")]
    daily = dict(db.execute("SELECT field,unit FROM daily WHERE date='2026-01-01'"))
    assert len(daily) == 13
    assert daily["entropy"] is None
    assert daily["nonRemHeartRateBeatsPerMinute"] == "bpm"
    assert daily["baselineTemperatureCelsius"] == "°C"


def test_sessions_and_replay(paths, db):
    first = ingest.ingest_all(paths, db)
    assert ingest.ingest_all(paths, db) == {"skipped": 0}
    assert ingest.ingest_all(paths, db, force=True) == first
    for table, n in dict(samples=9, intervals=3, daily=13, sessions=2,
                         sleep_stages=2, ingested_fetches=14).items():
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (n,)
    assert [(label, json.loads(summary)) for label, summary in db.execute(
        "SELECT label,summary_json FROM sessions ORDER BY data_type")] == [
            ("walking", {"exerciseType": "walking", "activeDuration": "3600s"}),
            ("main", {"minutesAsleep": "60"})]
    assert db.execute("SELECT seq,stage FROM sleep_stages ORDER BY seq").fetchall() == [(0, "LIGHT"), (1, "DEEP")]
    point = json.loads(next((paths.raw_dir / "sleep").glob("*/page*")).read_text())["dataPoints"][0]
    point["sleep"].update(metadata={"mainSleep": False}, stages=[])
    archive(paths, "sleep", [point, {"sleep": {"interval": point["sleep"]["interval"]}}])
    ingest.ingest_all(paths, db, force=True)
    assert set(db.execute("SELECT label FROM sessions WHERE data_type='sleep'")) == {("nap",), (None,)}
    assert not db.execute("SELECT * FROM sleep_stages").fetchall()


def test_skips(paths, db):
    sample = {"physicalTime": "2026-01-02T01:00:00Z"}
    archive(paths, "heart-rate-variability", [
        {"heartRateVariability": {"sampleTime": sample, "standardDeviationMilliseconds": 3,
                                  "rootMeanSquareOfSuccessiveDifferencesMilliseconds": "bad"}},
        {}, None, {"heartRateVariability": {"sampleTime": sample}}])
    archive(paths, "steps", [{}], "failed")
    archive(paths, "unknown", [{}])
    archive(paths, "_meta", [{}])
    with pytest.warns(UserWarning, match="unknown") as caught:
        assert ingest.ingest_all(paths, db)["skipped"] == 3
    assert len(caught) == 1
    assert db.execute("SELECT value FROM samples JOIN fetches f ON f.id=fetch_no WHERE f.fetch_id='later'").fetchall() == [(3,)]
    assert db.execute("SELECT n_points FROM ingested_fetches WHERE fetch_id='later'").fetchall() == [(1,)]


def test_rollback(paths, db):
    next(paths.raw_dir.glob("heart-rate/*/page-0002.json")).write_text("{")
    with pytest.raises(json.JSONDecodeError):
        ingest.ingest_all(paths, db)
    assert db.execute("SELECT count(*) FROM samples WHERE data_type='heart-rate'").fetchone() == (0,)


def test_commands(paths, monkeypatch, capsys):
    monkeypatch.setattr(ingest, "get_paths", lambda: paths)
    archive(paths, "steps", [], "failed")
    parser = argparse.ArgumentParser()
    ingest.register(parser.add_subparsers())
    for argv in [["ingest", "--force"], ["status"]]:
        args = parser.parse_args(argv)
        assert args.handler(args) == 0
    output = capsys.readouterr().out
    assert "complete=14 failed=1" in output
    assert "取り込み済み取得数 14" in output
    assert "heart-rate 2 2025-12-31T23:59:59.123Z 2026-01-01T00:00:00Z" in output


def test_name_with_empty_id_is_not_used_as_key():
    # Real API responses for respiratory-rate-sleep-summary carry
    # "users/<id>/dataTypes/<type>/dataPoints/" (empty ID) on every point.
    from pha.ingest import _point_name

    assert _point_name({"name": "users/1/dataTypes/x/dataPoints/"}) is None
    assert _point_name({"name": "users/1/dataTypes/x/dataPoints/abc"}) == "users/1/dataTypes/x/dataPoints/abc"
    assert _point_name({}) is None


def test_migrate_from_version_3(tmp_path):
    """Version 3 stored the source and fetch text in every row; the conversion keeps every value."""
    paths = Paths(tmp_path, tmp_path / "output")
    paths.db_dir.mkdir(parents=True)
    hashed = "ab" * 32
    with closing(sqlite3.connect(paths.db_dir / "health.sqlite3")) as old:
        old.executescript("""
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta VALUES ('schema_version', '3');
            CREATE TABLE samples (data_type TEXT NOT NULL, point_key TEXT NOT NULL, field TEXT NOT NULL,
                time_utc TEXT NOT NULL, utc_offset TEXT, value REAL NOT NULL, unit TEXT,
                source_json TEXT, fetch_id TEXT NOT NULL, PRIMARY KEY (data_type, point_key, field));
            CREATE TABLE intervals (data_type TEXT NOT NULL, point_key TEXT NOT NULL, field TEXT NOT NULL,
                start_utc TEXT NOT NULL, end_utc TEXT NOT NULL, start_offset TEXT, end_offset TEXT,
                value REAL NOT NULL, unit TEXT, source_json TEXT, fetch_id TEXT NOT NULL,
                PRIMARY KEY (data_type, point_key, field));
        """)
        old.executemany("INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?)", [
            ("heart-rate", hashed, "beatsPerMinute", "2026-01-01T00:00:00Z", "0s", 60, "bpm", '{"a": 1}', "f1"),
            ("heart-rate", "named", "beatsPerMinute", "2026-01-01T00:01:00Z", None, 61, "bpm", None, "f2"),
        ])
        old.execute("INSERT INTO intervals VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    ("steps", hashed, "count", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z",
                     None, None, 12, None, '{"a": 1}', "f1"))
        old.commit()
    with closing(ingest.connect(paths)) as conn:
        ingest.ingest_all(paths, conn)
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == (str(SCHEMA_VERSION),)
        rows = conn.execute("""SELECT point_key, value, s.json, f.fetch_id FROM samples
            LEFT JOIN sources s ON s.id=source_id JOIN fetches f ON f.id=fetch_no ORDER BY value""").fetchall()
        assert rows == [(hashed[:24], 60, '{"a": 1}', "f1"), ("named", 61, None, "f2")]
        assert conn.execute("SELECT point_key, value, source_id FROM intervals").fetchall() == [(hashed[:24], 12, 1)]
        assert "source_json" not in {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
