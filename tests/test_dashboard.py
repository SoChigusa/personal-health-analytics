import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from pha import cli, dashboard, demo
from pha.schema import DB_FILENAME


@pytest.fixture
def app(tmp_path, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    path = demo.make_demo_db(tmp_path / "db" / DB_FILENAME)
    return testing.AppTest.from_file(str(dashboard.APP), default_timeout=15), path


def test_dashboard(app, monkeypatch):
    at, path = app
    monkeypatch.setitem(sys.modules, "pha.quality", None)
    at.run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["概要", "心拍数", "睡眠", "回復", "活動", "日次指標"]
    assert any(m.value == "データ品質は未対応" for m in at.info)
    assert len(at.get("plotly_chart")) == 16
    at.checkbox[0].check().run()
    assert not at.exception
    at.date_input[0].set_value(
        (pd.Timestamp("2025-01-01").date(), pd.Timestamp("2025-01-03").date())
    ).run()
    assert not at.exception
    path.unlink()
    at.run()
    assert "pha sync" in at.warning[0].value


def test_quality(app, monkeypatch):
    at, _path = app
    day = "2026-01-05"
    quality = SimpleNamespace(
        summary=lambda db: {"日数": 7},
        wear_by_day=lambda db: pd.DataFrame({"date": [day], "wear_hours": [23]}),
        presence_by_day=lambda db: pd.DataFrame({"steps": [1]}, index=[day]),
        rollup_check=lambda db: pd.DataFrame(
            {"date": [day], "data_type": ["steps"], "diff": [1], "status": ["差あり"]}
        ),
        daily_metric_notes=lambda db: pd.DataFrame(
            {"date": [day], "missing_types": [["HRV"]], "main_sleep_minutes": [420]}
        ),
        gaps=lambda db: pd.DataFrame(
            {"start_utc": [day], "end_utc": [day + "T00:30Z"], "minutes": [30]}
        ),
    )
    monkeypatch.setitem(sys.modules, "pha.quality", quality)
    at.run()
    assert not at.exception
    assert "差あり" in at.warning[0].value
    assert len(at.get("plotly_chart")) == 18


def test_cli(monkeypatch, capsys):
    monkeypatch.setattr(dashboard, "find_spec", lambda _: None)
    assert cli.main(["dashboard"]) == 1
    assert "pip install -e '.[dashboard]'" in capsys.readouterr().err
    monkeypatch.setattr(dashboard, "find_spec", lambda _: True)

    def launch(cmd, env):
        from pathlib import Path

        assert cmd[1:] == [
            "-m",
            "streamlit",
            "run",
            str(dashboard.APP),
            "--server.address=localhost",
            "--server.port",
            "8765",
        ]
        assert (Path(env["PHA_DATA_DIR"]) / "db" / DB_FILENAME).is_file()
        return 0

    monkeypatch.setattr(dashboard.subprocess, "call", launch)
    assert cli.main(["dashboard", "--demo", "--port", "8765"]) == 0


def test_all_charts(app):
    import sqlite3
    from contextlib import closing

    pytest.importorskip("pha.quality")
    at, path = app
    with closing(sqlite3.connect(path)) as db, db:
        for kind, field, unit in [
            ("distance", "millimeters", "mm"),
            ("active-energy-burned", "kcal", "kcal"),
        ]:
            db.execute(
                """INSERT INTO intervals SELECT ?,point_key,?,start_utc,end_utc,start_offset,end_offset,10,?,NULL,'demo'
                          FROM intervals WHERE data_type='steps' LIMIT 1""",
                (kind, field, unit),
            )
    at.run()
    assert not at.exception
    assert len(at.get("plotly_chart")) == 20


def test_unique_type_names():
    from pha.ingest import TYPES
    from pha.labels import NAMES

    assert len({NAMES[kind] for kind in TYPES}) == len(TYPES)


def test_sync_display(app, monkeypatch):
    import sqlite3
    from contextlib import closing

    monkeypatch.setenv("TZ", "Asia/Tokyo")
    at, path = app
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany(
            "INSERT INTO sync_state(data_type,last_run_utc,last_status,last_error) VALUES (?,?,?,?)",
            [
                ("oxygen-saturation", "2026-01-05T16:23:45Z", "success", None),
                ("daily-oxygen-saturation", "2026-01-05T16:22:45Z", "failed", "demo"),
            ],
        )
    at.run()
    assert not at.exception
    assert not at.sidebar.dataframe
    assert at.sidebar.caption[-1].value == "最終同期：2026-01-06 01:23（1 種別で失敗）"
    sync = at.dataframe[0].value
    assert sync["最終同期（現地）"].tolist() == ["2026-01-06 01:23", "2026-01-06 01:22"]
    assert sync["状態"].tolist() == ["成功", "失敗"]
    assert sync["エラー"].tolist() == ["", "demo"]


def test_single_night_with_history(app):
    import sqlite3
    from contextlib import closing
    from datetime import date

    at, path = app
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""UPDATE sessions SET summary_json='{"minutesAsleep":420}'""")
    day = date(2026, 1, 11)
    at.run()
    at.date_input[0].set_value((day, day)).run()
    assert not at.exception
    metrics = {m.label: m for m in at.metric}
    assert metrics["総合スコア"].value
    assert metrics["睡眠時間"].delta == "+0.0"
    assert metrics["規則性"].value
    assert metrics["睡眠構成"].value == ""
    assert at.tabs[2].expander[-1].label == "スコアの計算方法"
    assert at.tabs[3].expander[0].label == "回復スコアの計算方法"
    assert len(at.tabs[3].metric) == 6
    assert metrics["回復"].value == ""
    assert "あと 1 日分" in at.tabs[3].info[0].value
