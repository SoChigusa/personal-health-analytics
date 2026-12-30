import argparse
from contextlib import closing
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from pha.rawfile import read_page
from pha import ingest, sync
from pha.config import get_paths


@pytest.fixture
def setup_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path / "data"))
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 20, 18, tzinfo=UTC)
    monkeypatch.setattr(sync, "datetime", clock)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers()
    sync.register(commands, lambda paths: lambda: "fake")
    ingest.register(commands)
    responses = {}
    calls = []

    def get(self, url, params, **kwargs):
        name = url.split("/")[-2]
        calls.append((name, params["filter"]))
        body = responses.get(name, [])
        response = Mock(status_code=403 if body is None else 200)
        response.json.return_value = {"dataPoints": body}
        return response

    monkeypatch.setattr("requests.Session.get", get)
    monkeypatch.setattr("requests.Session.post", Mock(return_value=Mock(status_code=403)))

    def run(*argv):
        args = parser.parse_args(argv)
        return args.handler(args)

    return run, responses, calls, clock, get_paths()


def sample(second, value):
    return {"heartRate": {"sampleTime": {"physicalTime": f"2026-12-20T17:00:0{second}Z"},
                          "beatsPerMinute": str(value)}}


def test_overlap_replay_and_migration(setup_sync, capsys):
    run, responses, calls, clock, paths = setup_sync
    args = ("sync", "--types", "heart-rate,daily-resting-heart-rate", "--tz", "Asia/Tokyo")
    responses["heart-rate"] = [sample(1, 80), sample(2, 90)]
    daily = {"date": {"year": 2026, "month": 12, "day": 21}, "beatsPerMinute": "60"}
    responses["daily-resting-heart-rate"] = [{"dailyRestingHeartRate": daily}]
    assert run(*args) == 0
    assert len(calls) == 31
    assert "2026-11-20T18:00:00Z" in calls[0][1]
    assert "2026-12-22" in calls[-1][1]
    calls.clear()
    clock.now.return_value = datetime(2026, 12, 20, 19, tzinfo=UTC)
    responses["heart-rate"] = [sample(1, 75)]
    daily["beatsPerMinute"] = "65"
    assert run(*args) == 0
    assert len(calls) == 3
    assert "2026-12-19T18:00:00Z" in calls[0][1]
    assert "2026-12-19" in calls[-1][1]
    assert "削除 1件" in capsys.readouterr().out
    with closing(ingest.connect(paths)) as db:
        def snapshot():
            return [db.execute("SELECT value,point_key,f.fetch_id FROM samples JOIN fetches f "
                               "ON f.id=fetch_no").fetchall(),
                    db.execute("SELECT value,point_key,fetch_id FROM daily").fetchall()]

        expected = snapshot()
        assert [[r[0] for r in rows] for rows in expected] == [[75], [65]]
        assert run("ingest", "--force") == 0
        assert snapshot() == expected
        with db:
            db.execute("UPDATE meta SET value='1'")
            db.execute("UPDATE samples SET point_key='old'")
        assert run("ingest") == 0
        assert "スキーマが変わったため再構築します" in capsys.readouterr().out
        assert snapshot() == expected
        assert db.execute("SELECT value FROM meta").fetchone() == (str(ingest.SCHEMA_VERSION),)


def test_failure_and_status(setup_sync, capsys):
    run, responses, calls, clock, paths = setup_sync
    args = ("sync", "--types", "heart-rate,steps", "--initial-days", "1")
    responses["heart-rate"] = [sample(1, 80)]
    assert run(*args) == 0
    responses["heart-rate"] = None
    clock.now.return_value = datetime(2026, 12, 21, 12, tzinfo=UTC)
    assert run(*args) == 1
    with closing(ingest.connect(paths)) as db:
        end, status, error = db.execute("""SELECT last_success_end_utc,last_status,last_error
            FROM sync_state WHERE data_type='heart-rate'""").fetchone()
        assert end == "2026-12-20T18:00:00+00:00"
        assert status == "failed" and "403" in error
        assert db.execute("SELECT value FROM samples").fetchall() == [(80,)]
        assert db.execute("SELECT last_success_end_utc FROM sync_state WHERE data_type='steps'").fetchone() == (
            "2026-12-21T12:00:00+00:00",)
    assert run("status") == 0
    assert "heart-rate " + end in capsys.readouterr().out


def test_dry_run(setup_sync, capsys):
    run, _, calls, _, paths = setup_sync
    assert run("sync", "--dry-run", "--tz", "Asia/Tokyo") == 0
    assert not calls and not paths.data_dir.exists()
    assert 'sleep.interval.civil_end_time < "2026-12-22"' in capsys.readouterr().out


def test_natural_keys():
    def key(point):
        return ingest._convert("heart-rate", point, "test")[0][0][1]
    point = sample(1, 80)
    point["name"] = "users/1/dataTypes/heart-rate/dataPoints/"
    assert key(point) == key(sample(1, 75))
    point["dataSource"] = {"platform": "test"}
    assert key(point) != key(sample(1, 75))


def test_full_and_sleep_stage_deletion(setup_sync):
    run, responses, calls, _, paths = setup_sync
    args = ("sync", "--types", "sleep", "--tz", "UTC")
    interval = {"startTime": "2026-12-19T01:00:00Z", "endTime": "2026-12-19T06:00:00Z"}
    responses["sleep"] = [{"name": "users/1/dataTypes/sleep/dataPoints/1",
                           "sleep": {"interval": interval, "stages": [dict(interval, type="DEEP")]}}]
    assert run(*args) == 0
    responses["sleep"] = []
    assert run(*args, "--full", "--initial-days", "7") == 0
    assert "2026-12-13" in calls[-1][1]
    with closing(ingest.connect(paths)) as db:
        for table in ("sessions", "sleep_stages"):
            assert not db.execute(f"SELECT * FROM {table}").fetchall()


def test_invalid_snapshot_rolls_back(setup_sync):
    run, responses, _, _, paths = setup_sync
    args = ("sync", "--types", "heart-rate", "--initial-days", "1")
    responses["heart-rate"] = [sample(1, 80)]
    assert run(*args) == 0
    responses["heart-rate"] = [sample(1, 90), {}]
    assert run(*args) == 1
    with closing(ingest.connect(paths)) as db:
        assert db.execute("SELECT value FROM samples").fetchall() == [(80,)]
        with pytest.warns(UserWarning, match="変換失敗"):
            ingest.ingest_all(paths, db, force=True)
        assert db.execute("SELECT value FROM samples").fetchall() == [(80,)]


def test_prune_keeps_points_near_start_of_civil_filtered_window(tmp_path, monkeypatch):
    # Civil-time filters use each point's own offset, so a point recorded in another
    # time zone near the window start may not have been re-fetched: it must survive.
    from pha import ingest
    from pha.config import Paths

    paths = Paths(tmp_path / "data", tmp_path / "out")
    paths.ensure_dirs()
    db = ingest.connect(paths)
    row = lambda key, start: ("steps", key, "count", start, start, "0s", "0s", 1.0, "steps", None, "old")
    db.executemany("INSERT INTO intervals VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        row("near", "2026-12-10T05:00:00Z"),   # 1 h after window start
        row("far", "2026-12-10T20:00:00Z"),    # 16 h after window start
        row("before", "2026-12-09T23:00:00Z"),  # outside the window
    ])
    manifest = {"start": "2026-12-10T00:00:00-04:00", "end": "2026-12-12T00:00:00-04:00",
                "filter": 'steps.interval.civil_start_time >= "2026-12-10T00:00:00"'}
    assert ingest._prune(db, "steps", "intervals", manifest, "new") == 1
    left = {k for (k,) in db.execute("SELECT point_key FROM intervals")}
    assert left == {"near", "before"}

    # Physical-time filters need no margin.
    manifest["filter"] = 'steps.interval.start_time >= "2026-12-10T04:00:00Z"'
    assert ingest._prune(db, "steps", "intervals", manifest, "new") == 1
    db.close()


def test_rollup(setup_sync, monkeypatch, capsys):
    import json
    run, _, _, _, paths = setup_sync
    response = Mock(status_code=200)
    body = {"rollupDataPoints": [{"civilStartTime": {"date": dict(year=2026, month=12, day=20)},
                                  "steps": {"countSum": "0"}}]}
    response.json.return_value = body
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.Session.post", post)
    args = ("sync", "--types", "steps", "--initial-days", "1", "--tz", "UTC")
    assert run(*args) == 0
    manifest, = (paths.raw_dir / "_rollup").glob("steps/*/manifest.json")
    assert json.loads(manifest.read_text())["request_bodies"] == [post.call_args.kwargs["json"]]
    assert read_page(manifest.parent, "page-0001.json.gz") == body
    assert run(*args, "--no-rollup") == 0
    post.assert_called_once()
    post.side_effect = RuntimeError()
    assert run(*args) == 0
    assert "警告" in capsys.readouterr().out
    with closing(ingest.connect(paths)) as conn:
        conn.execute("UPDATE meta SET value='2'")
        conn.execute("DELETE FROM api_daily_rollups")
        ingest.ingest_all(paths, conn)
        assert conn.execute("SELECT date,value FROM api_daily_rollups").fetchall() == [("2026-12-20", 0)]
