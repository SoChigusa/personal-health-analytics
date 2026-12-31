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
    monkeypatch.setenv("PHA_DASHBOARD_ALL_TABS", "1")
    path = demo.make_demo_db(tmp_path / "db" / DB_FILENAME)
    return testing.AppTest.from_file(str(dashboard.APP), default_timeout=15), path


def test_dashboard(app, monkeypatch):
    at, path = app
    monkeypatch.setitem(sys.modules, "pha.quality", None)
    at.run()
    assert not at.exception
    assert any(b.label == "テストメールを送る" for b in at.button)
    assert [t.label for t in at.tabs] == [
        "概要",
        "心拍数",
        "睡眠",
        "回復",
        "記録",
        "分析",
        "レポート",
        "活動",
        "日次指標",
        "設定",
    ]
    assert any(m.value == "データ品質は未対応" for m in at.info)
    assert len(at.get("plotly_chart")) - len(at.tabs[5].get("plotly_chart")) == 16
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
    from importlib import import_module

    # Load feature extraction with the real quality module before stubbing the overview.
    import_module("pha.features")

    at, _path = app
    day = "2026-01-05"
    quality = SimpleNamespace(
        summary=lambda db, tables: {"日数": 7},
        cached_tables=lambda db: (
            pd.DataFrame({"steps": [1]}, index=[day]),
            pd.DataFrame({"date": [day], "wear_hours": [23]}),
            pd.DataFrame({"start_utc": [day], "end_utc": [day + "T00:30Z"], "minutes": [30]}),
        ),
        rollup_check=lambda db: pd.DataFrame(
            {"date": [day], "data_type": ["steps"], "diff": [1], "status": ["差あり"]}
        ),
        daily_metric_notes=lambda db: pd.DataFrame(
            {"date": [day], "missing_types": [["HRV"]], "main_sleep_minutes": [420]}
        ),
    )
    monkeypatch.setitem(sys.modules, "pha.quality", quality)
    at.run()
    assert not at.exception
    assert "差あり" in at.warning[0].value
    assert at.tabs[5].multiselect[0].proto.placeholder == "除外なし"
    assert len(at.get("plotly_chart")) - len(at.tabs[5].get("plotly_chart")) == 18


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
            "--client.toolbarMode=viewer",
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
    assert len(at.get("plotly_chart")) - len(at.tabs[5].get("plotly_chart")) == 20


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
    assert metrics["睡眠時間"].delta == "0"
    assert metrics["規則性"].value
    assert metrics["睡眠構成"].value == ""
    assert at.tabs[2].expander[-1].label == "スコアの計算方法"
    assert at.tabs[3].expander[0].label == "回復スコアの計算方法"
    assert len(at.tabs[3].metric) == 6
    assert metrics["回復"].value == ""
    assert "あと 1 日分" in at.tabs[3].info[0].value


def test_record_flow(app, monkeypatch):
    from unittest.mock import Mock
    from pha import report, quality

    daily = Mock(wraps=report.daily_summary)
    overview = Mock(wraps=quality.summary)
    monkeypatch.setattr(report, "daily_summary", daily)
    monkeypatch.setattr(quality, "summary", overview)
    at, path = app
    at.run()
    at.number_input[0].set_value(55.0)
    at.text_input[0].set_value("合成記録")
    at.button[0].click().run()
    assert not at.exception
    assert daily.call_count == 2
    assert overview.call_count == 1
    assert "55mg" in [t.value for t in at.tabs[4].text]
    assert at.tabs[4].button[-1].disabled
    at.tabs[4].checkbox[0].check().run()
    at.tabs[4].button[-1].click().run()
    assert not at.exception
    assert not at.tabs[4].checkbox


def test_analysis_figures():
    from pha.dashboard import analysis_view as av
    from pha import correlate

    dates = pd.date_range("2026-01-01", periods=24)
    df = pd.DataFrame(
        dict(
            steps=range(24),
            sleep_score=range(24),
            caffeine_count=[0, 1] * 12,
            low_wear=False,
            short_night=False,
            event_excluded=False,
        ),
        index=dates,
    )
    for i, key in enumerate(["low_wear", "short_night", "event_excluded"]):
        df.loc[dates[3 * i + 2], key] = True
    df.loc[dates[12], "steps"] = float("nan")
    fig = av.scatter(df, "steps", "sleep_score", 1)
    assert len(fig.data[0].x) == 16
    assert fig.data[0].text[0] == "2026-01-01"
    assert fig.data[0].y[0] == 1
    assert len(fig.data[1].x) == 6
    assert list(av.lag_chart(df, "steps", "sleep_score").data[0].x) == list(
        range(-2, 4)
    )
    boxes = av.distribution(df, "caffeine", "sleep_score")
    result = correlate.compare_event(df, "caffeine", "sleep_score")
    assert [len(t.y) for t in boxes.data] == [
        result[k]["n"] for k in ("without", "with")
    ]


def test_deviation_history():
    from pha.dashboard import analysis_view as av

    dates = pd.date_range("2026-01-01", periods=30)
    df = pd.DataFrame({"tst_min": 420.0}, index=dates)
    df.loc[dates[[15, 29]], "tst_min"] = 300
    day = dates[-1].date()
    rows = av.deviations(df, day, day)
    assert [row["期間"] for row in rows] == [str(day)]
    df["event_excluded"] = df.index == dates[-1]
    assert not av.deviations(df, day, day)


def test_deviation_overlaps_start(monkeypatch):
    from pha.dashboard import analysis_view as av

    dates = pd.date_range("2026-12-09", periods=8)
    detected = pd.DataFrame(
        dict(start_date=[dates[0]], end_date=[dates[-1]], kind=["level_shift"], message=["例"])
    )
    monkeypatch.setattr(av.anomaly, "detect", lambda history: detected)
    rows = av.deviations(pd.DataFrame(index=dates), dates[4].date(), dates[-1].date())
    assert rows[0]["期間"] == "2026-12-09〜2026-12-16"


@pytest.mark.parametrize("days", [10, 15])
def test_lag_chart_short_history(days):
    from pha.dashboard import analysis_view as av

    df = pd.DataFrame(
        dict(steps=range(days), sleep_score=range(days)),
        index=pd.date_range("2026-01-01", periods=days),
    )
    fig = av.lag_chart(df, "steps", "sleep_score")
    bars = fig.data[0]
    assert list(fig.layout.xaxis.tickvals) == list(range(-2, 4))
    assert "n=%{customdata}日" in bars.hovertemplate
    notes = {a.x: a.text for a in fig.layout.annotations}
    for lag, rho, n in zip(bars.x, bars.y, bars.customdata):
        assert n == days - abs(lag)
        if n < 14:
            assert pd.isna(rho)
            assert notes[lag] == f"不足<br>（{n}日）"
        else:
            assert rho == pytest.approx(1)
            assert lag not in notes


def test_report_consent_and_export(app, monkeypatch, tmp_path):
    at, _ = app
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path))
    secrets = tmp_path / "secrets"
    secrets.mkdir(exist_ok=True)
    (secrets / "llm.json").write_text('{"base_url":"http://localhost:8080"}')
    calls = []

    def explain(summary, kind, paths):
        calls.append(kind)
        return {"text": "合成結果", "model": "テスト", "base_url": "http://localhost:8080"}

    monkeypatch.setitem(
        sys.modules,
        "pha.llm",
        SimpleNamespace(
            is_enabled=lambda paths: True,
            build_messages=lambda s, k: [{"content": k}],
            explain=explain,
        ),
    )
    at.run()
    assert not at.exception
    assert at.tabs[6].button[1].disabled
    at.tabs[6].checkbox[0].check().run()
    assert not calls
    at.tabs[6].button[1].click().run()
    assert calls == ["daily"]
    assert "合成結果" in [item.value for item in at.tabs[6].text]
    at.tabs[6].radio[0].set_value("週次").run()
    assert at.tabs[6].button[1].disabled
    at.tabs[6].button[0].click().run()
    assert (
        "週次レポート" in next((tmp_path / "reports").glob("weekly-*.html")).read_text()
    )


def test_report_actions(app, monkeypatch):
    from unittest.mock import Mock
    from pha import report

    daily = Mock(wraps=report.daily_summary)
    monkeypatch.setattr(report, "daily_summary", daily)
    at, _ = app
    at.run()

    def click(label):
        next(b for b in at.tabs[6].button if b.label == label).click().run()
        assert not at.exception
        assert not at.tabs[6].error

    click("提案を更新")
    tab = at.tabs[6]
    next(t for t in tab.text_input if t.label == "メモ").set_value("合成メモ")
    click("👍")
    click("採用")
    assert any("採用（1件）" in m.value for m in at.tabs[6].markdown)
    tab = at.tabs[6]
    next(t for t in tab.text_input if t.label == "タイトル").set_value("合成実験")
    next(t for t in tab.text_input if t.label == "やること").set_value("散歩")
    tab.date_input[-1].set_value(tab.date_input[0].value)
    click("計画を保存")
    click("開始")
    click("終了")
    click("振り返る")
    assert daily.call_count == 1
    assert any("95%区間" in m.value for m in at.tabs[6].markdown)


def test_mobile(app, monkeypatch):
    import sqlite3
    from pha.config import get_paths
    from pha.dashboard.access import access_key

    at, path = app
    monkeypatch.setenv("PHA_DASHBOARD_LAN", "1")
    at.query_params.update(view="record", date="2020-01-01")
    at.run()
    assert at.error[0].value == "アクセス鍵が必要です" and not at.tabs
    at.query_params["key"] = access_key(get_paths())
    at.run()
    assert not at.exception and not at.tabs
    assert str(at.date_input[0].value) == "2020-01-01"
    at.number_input[0].set_value(88.0)
    at.button[0].click().run()
    assert at.success[0].value == "保存しました"
    with sqlite3.connect(path) as db:
        assert db.execute("select amount from events where date='2020-01-01'").fetchall() == [(88,)]
    access_key(get_paths(), rotate=True)
    at.run()
    assert at.error


def test_mobile_existing(app):
    import sqlite3
    from pha import events

    at, path = app
    with sqlite3.connect(path) as db:
        events.add_event(db, "caffeine", "2020-01-01", "10:00", 95)
        events.add_event(db, "custom", "2020-01-01", note="other")
        for kind in ("exercise_note", "nap_note"):
            events.add_event(db, kind, "2020-01-01", amount=23)
        db.execute("""INSERT INTO sessions VALUES ('exercise','test-key','2020-01-01T01:00:00Z',
            '2020-01-01T01:30:00Z','0s','0s','HIKING',NULL,NULL,'test')""")
    at.query_params.update(view="record", date="2020-01-01")
    at.run()
    assert at.selectbox[0].value == 95
    assert at.subheader[0].value == "機器のデータから分かったこと（入力不要）"
    assert any("ハイキング" in t.value for t in at.text)
    assert len(at.number_input) == 1
    assert at.time_input[0].value.hour == 10
    at.text_area[0].set_value("test")
    at.checkbox[0].check()
    at.button[0].click().run()
    assert not at.exception
    with sqlite3.connect(path) as db:
        saved = events.list_events(db, "2020-01-01", "2020-01-01")
        assert sorted(saved.kind) == ["caffeine", "custom", "exercise_note", "late_meal", "nap_note", "note"]



def test_only_selected_tab_is_computed(app, monkeypatch):
    at, _path = app
    monkeypatch.delenv("PHA_DASHBOARD_ALL_TABS")
    at.run()
    assert not at.exception
    assert len(at.tabs[0].get("plotly_chart")) == 2
    assert not at.tabs[1].get("plotly_chart") and not at.tabs[5].get("plotly_chart")
    at.session_state["tab"] = "心拍数"
    at.run()
    assert not at.exception
    assert at.tabs[1].get("plotly_chart") and not at.tabs[0].get("plotly_chart")


def test_advice_on_overview(app, tmp_path, monkeypatch):
    from datetime import datetime

    from pha import advice
    from pha.config import get_paths
    from pha.resources import local_zone

    at, _ = app
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path / "output"))
    paths = get_paths()
    today = datetime.now(local_zone()).date().isoformat()
    monkeypatch.setattr(advice, "enabled", lambda p: True)

    def create(p, summary):
        advice.path(p, today).parent.mkdir(parents=True, exist_ok=True)
        advice.path(p, today).write_text("今日は散歩をしましょう。", "utf-8")
        return "今日は散歩をしましょう。"

    monkeypatch.setattr(advice, "create", create)
    at.run()
    assert not at.exception
    button = next(b for b in at.button if b.label == "今日の助言を作る")
    button.click().run()
    # The demo data ends before today, so nothing is sent and the reason is shown.
    assert any("今朝の睡眠データがまだ届いていません" in w.value for w in at.warning)
    create(paths, None)
    at.run()
    assert any("今日は散歩をしましょう。" in m.value for m in at.markdown)
    assert not any(b.label == "今日の助言を作る" for b in at.button)
