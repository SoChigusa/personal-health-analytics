import gzip
import argparse
import json
from datetime import datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import requests

from pha.api import ApiError, HealthClient
from pha.config import Paths
from pha.rawfile import read_page
from pha.fetch import compress_archives, build_time_filter, fetch_range, register

ZONE = ZoneInfo("America/New_York")
START = datetime(2026, 3, 8, tzinfo=ZONE)
END = START + timedelta(days=1)


def test_filters():
    def condition(kind, field):
        return build_time_filter(dict(kind=kind, filter_time_field=field), START, END, ZONE)

    assert condition("sample", "x.physical_time") == (
        'x.physical_time >= "2026-03-08T05:00:00Z" AND x.physical_time < "2026-03-09T04:00:00Z"')
    for kind, field in [("daily", "x.date"), ("session", "sleep.interval.civil_end_time")]:
        assert condition(kind, field) == f'{field} >= "2026-03-08" AND {field} < "2026-03-09"'
    with pytest.raises(ValueError, match="一覧取得非対応"):
        condition("daily", None)


def reply(body, status=200):
    return Mock(status_code=status, json=Mock(return_value=body))


@pytest.mark.parametrize("failed", [False, True])
def test_archive(tmp_path, failed):
    paths = Paths(tmp_path, tmp_path)
    session = Mock(spec=requests.Session)
    body = {"dataPoints": [{"name": "合成", "extra": None}], "nextPageToken": "abc"}
    session.get.side_effect = [reply(body), reply({"error": {"message": "scope secret"}}, 403)
                               if failed else reply({})]
    client = HealthClient(lambda: "secret", session)
    if failed:
        with pytest.raises(ApiError):
            fetch_range(client, paths, "heart-rate", START, END, ZONE)
        dest, = (paths.raw_dir / "heart-rate").iterdir()
    else:
        dest = fetch_range(client, paths, "heart-rate", START, END, ZONE)
        assert read_page(dest, "page-0002.json.gz") == {}
    assert read_page(dest, "page-0001.json.gz") == body
    raw = (dest / "manifest.json").read_text()
    assert "secret" not in raw
    record = json.loads(raw)
    assert record["status"] == ("failed" if failed else "complete")
    assert bool(record["error"]) == failed
    assert len(record["pages"]) == (1 if failed else 2)
    assert record["pages"][0]["n_points"] == 1
    assert "filter=" in record["pages"][0]["request_url"]


def test_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    get = Mock(side_effect=[reply({}, 403), reply({}), reply({"nextPageToken": "abc"}),
                            reply({"pairedDevices": [{"name": "synthetic"}]})])
    monkeypatch.setattr(requests.Session, "get", get)
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(), lambda paths: lambda: "secret")
    args = parser.parse_args("fetch --types steps,sleep --tz Asia/Tokyo".split())
    assert args.handler(args) == 1
    assert "sleep 成功 0件" in capsys.readouterr().out
    args = parser.parse_args(["devices"])
    assert args.handler(args) == 0
    assert "synthetic" in capsys.readouterr().out
    assert len(list((tmp_path / "raw/_meta").glob("*/page-*.json.gz"))) == 2


def test_chunk_boundaries(tmp_path):
    session = Mock(spec=requests.Session)
    session.get.return_value = reply({})
    dest = fetch_range(HealthClient(lambda: "secret", session), Paths(tmp_path, tmp_path),
                       "heart-rate", START, END + timedelta(days=1), ZONE)
    first, second = [c.kwargs["params"]["filter"] for c in session.get.call_args_list]
    assert first.endswith('< "2026-03-09T05:00:00Z"')
    assert '>= "2026-03-09T05:00:00Z"' in second
    assert second.endswith('< "2026-03-10T04:00:00Z"')
    assert len(list(dest.glob("page-*.json.gz"))) == 2


def test_interval_types_are_fetched_one_day_per_request(tmp_path):
    # Regression: a multi-day steps query lost points across pages (observed 2026-12-20).
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from pha import fetch
    from pha.api import PageResult
    from pha.config import Paths

    class Client:
        def __init__(self):
            self.filters = []

        def list_data_points_pages(self, data_type, filter, page_size=None, data_source_family=None):
            self.filters.append(filter)
            yield PageResult("u", {}, 200, "2026-12-20T00:00:00Z", {"dataPoints": []})

    zone = ZoneInfo("America/Los_Angeles")
    client = Client()
    paths = Paths(tmp_path / "data", tmp_path / "out")
    fetch.fetch_range(client, paths, "steps", datetime(2026, 12, 6, tzinfo=zone),
                      datetime(2026, 12, 9, tzinfo=zone), zone)
    assert len(client.filters) == 3
    assert '"2026-12-08"' in client.filters[-1] and '"2026-12-09"' in client.filters[-1]
    client.filters.clear()
    fetch.fetch_range(client, paths, "daily-resting-heart-rate", datetime(2026, 12, 6, tzinfo=zone),
                      datetime(2026, 12, 9, tzinfo=zone), zone)
    assert len(client.filters) == 1


def test_compress_archives(tmp_path):
    paths = Paths(tmp_path, tmp_path)
    dest = paths.raw_dir / "heart-rate" / "old"
    dest.mkdir(parents=True)
    body = {"dataPoints": [{"name": "合成"}]}
    (dest / "page-0001.json").write_text(json.dumps(body, ensure_ascii=False), "utf-8")
    original = (dest / "page-0001.json").read_bytes()
    manifest = {"status": "complete", "pages": [{"file": "page-0001.json", "n_points": 1}]}
    (dest / "manifest.json").write_text(json.dumps(manifest))
    assert compress_archives(paths) == 1
    assert not (dest / "page-0001.json").exists()
    assert json.loads((dest / "manifest.json").read_text())["pages"][0]["file"] == "page-0001.json.gz"
    assert gzip.decompress((dest / "page-0001.json.gz").read_bytes()) == original
    assert read_page(dest, "page-0001.json") == body  # An old manifest still finds the page.
    assert compress_archives(paths) == 0
