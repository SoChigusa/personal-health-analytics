from contextlib import closing
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from pha import backfill, fetch, ingest
from pha.api import ApiError, PageResult
from pha.config import Paths

ZONE = ZoneInfo("UTC")


def point(moment, bpm):
    # Synthetic values only.
    return {"heartRate": {"sampleTime": {"physicalTime": moment, "utcOffset": "0s"},
                          "beatsPerMinute": str(bpm)},
            "dataSource": {"device": {"displayName": "Synthetic"}}}


class Client:
    """Answers with the synthetic points whose time falls inside the requested day."""

    def __init__(self, points, fail_after=None):
        self.points, self.calls, self.fail_after = points, 0, fail_after

    def list_data_points_pages(self, data_type, condition, page_size):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise ApiError(503, "unavailable")
        start, end = (part.split('"')[1] for part in condition.split(" AND "))
        found = [p for p in self.points
                 if start <= p["heartRate"]["sampleTime"]["physicalTime"] < end]
        yield PageResult("https://example.invalid", {}, 200, datetime.now(UTC).isoformat(),
                         {"dataPoints": found})


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "DEFAULT_TYPES", ["heart-rate"])
    paths = Paths(tmp_path, tmp_path / "output")
    with closing(ingest.connect(paths)) as conn, conn:
        conn.execute("INSERT INTO fetches (id, fetch_id) VALUES (1, 'first')")
        conn.execute("""INSERT INTO samples VALUES ('heart-rate', 'k', 'beatsPerMinute',
            '2026-03-01T08:00:00Z', '0s', 60, 'bpm', NULL, 1)""")
    return paths


def test_walks_back_until_long_empty_stretch(paths):
    client = Client([point("2026-02-20T07:00:00Z", 55), point("2026-01-02T07:00:00Z", 50)])
    state, worked = backfill.run(paths, ZONE, client, budget_minutes=5)
    entry = state["heart-rate"]
    assert worked and entry["done"] and entry["points"] == 2
    assert entry["oldest"] <= "2026-01-02"
    # Stops once 90 days in a row came back empty.
    assert entry["checked_until"] < "2025-10-05"
    assert backfill.summary(state) == "完了（取り込み 2件）"
    with closing(ingest.connect(paths)) as conn:
        assert conn.execute("SELECT count(*) FROM samples").fetchone() == (3,)
    calls = client.calls
    assert backfill.run(paths, ZONE, client, budget_minutes=5)[1] is False
    assert client.calls == calls  # Nothing left to do.


def test_failure_keeps_progress(paths):
    client = Client([], fail_after=20)
    state, _ = backfill.run(paths, ZONE, client, budget_minutes=5)
    entry = state["heart-rate"]
    assert entry["error"] and not entry["done"]
    assert "前回の失敗" in backfill.summary(state)
    before = entry["before"]
    client.fail_after = None
    state, _ = backfill.run(paths, ZONE, client, budget_minutes=5)
    assert state["heart-rate"]["done"] and "error" not in state["heart-rate"]
    assert state["heart-rate"]["before"] < before


def test_nothing_synced_yet(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "DEFAULT_TYPES", ["heart-rate"])
    state, worked = backfill.run(Paths(tmp_path, tmp_path), ZONE, Client([]), budget_minutes=5)
    assert state == {} and not worked
    assert backfill.summary(state) == "未開始"
