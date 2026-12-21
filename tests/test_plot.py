import json
import re
import sqlite3
from contextlib import closing

from pha import demo, plot
from pha.labels import stage_label


def test_stage_label():
    assert stage_label("REM") == "レム睡眠"
    assert stage_label("OTHER") == "OTHER"


def test_figures(tmp_path):
    with closing(sqlite3.connect(demo.make_demo_db(tmp_path / "db", 2))) as db:
        figs = {k: f for k, _, f in plot.figures(db)}
        hr = figs[plot.HR].data[0]
        assert hr.type == "scattergl"
        assert list(hr.y).count(None) == 2
        assert len(hr.x) == 2 * (1440 - 45 + 1)
        assert len(figs[plot.HRV].data) == 2
        assert len(figs["daily"].data) == 6
        assert len(figs["sleep"].data) == 4
        hyp = figs["hypnogram"]
        labels = ["覚醒", "レム睡眠", "浅い睡眠", "深い睡眠"]
        assert list(hyp.layout.yaxis.categoryarray) == labels[::-1]
        assert set(hyp.data[0].y) - {None} == set(labels)
        for traces in (figs["sleep"].data, hyp.data[1:5]):
            assert [t.name for t in traces] == labels
            for stage, t in zip(("AWAKE", "REM", "LIGHT", "DEEP"), traces):
                color = t.marker.color if t.type == "bar" else t.line.color
                assert color == plot.STAGE_COLORS[stage]
        assert [t.visible for t in hyp.data] == [True] * 5 + [False] * 5
        buttons = hyp.layout.updatemenus[0].buttons
        assert [b.label for b in buttons] == ["2026-01-05", "2026-01-06"]
        assert buttons[1].args[0]["visible"] == [False] * 5 + [True] * 5
        intervals = plot.load_intervals(db, "steps")
        expected = intervals.groupby(intervals.local_time.dt.date).value.sum()
        bars = figs["steps-daily"].data[0]
        assert dict(zip(bars.customdata, bars.y)) == {
            str(day): total for day, total in expected.items()
        }
        assert len(figs["steps-daily"].data[0].x) == 2
        assert sum(figs["steps-hourly"].data[0].y) == sum(figs["steps"].data[0].y)
        stages = plot.load_sleep_stages(db, start="2026-01-06", end="2026-01-06")
        assert len(stages) == 20
        assert str(stages.local_time.iloc[0]) == "2026-01-05 23:00:00"


def test_offsets(tmp_path):
    with closing(sqlite3.connect(demo.make_demo_db(tmp_path / "db", 0))) as db:
        for offset in ("32400s", "-18000s", "1.25s"):
            db.execute(
                """INSERT INTO samples VALUES ('heart-rate',?,'beatsPerMinute',
                       '2026-01-01T00:00:00Z',?,60,'bpm',NULL,'test')""",
                (offset, offset),
            )
        rows = plot.load_samples(db, plot.HR)
        assert rows.time_utc.dt.tz is not None
        assert rows.local_time.dt.tz is None
        assert set(rows.local_time.dt.strftime("%F %T.%f")) == {
            "2026-01-01 09:00:00.000000",
            "2025-12-31 19:00:00.000000",
            "2026-01-01 00:00:01.250000",
        }


def test_html(tmp_path):
    path = demo.make_demo_db(tmp_path / "db", 1)
    index = plot.render(path, tmp_path, cdn=True)
    for page in (index, index.parent / "sleep.html", index.parent / "hypnogram.html"):
        html = page.read_text(encoding="utf8")
        # Plotly may encode Japanese characters as Unicode escapes.
        names = {json.loads(value) for value in re.findall(r'"name":\s*("[^"]*")', html)}
        assert {"覚醒", "レム睡眠", "浅い睡眠", "深い睡眠"} <= names
    assert index.read_text().count('src="https://cdn.plot.ly/') == 1
    assert len(list(index.parent.glob("*.html"))) == 9
    assert not (index.parent / "plotly.min.js").exists()
    local = plot.render(path, tmp_path)
    assert (local.parent / "plotly.min.js").is_file()
    for page in local.parent.glob("*.html"):
        assert page.read_text().count('src="plotly.min.js"') == 1
    empty = plot.render(path, tmp_path, start="2027-01-01")
    assert "データなし" in empty.read_text()


def test_daily_panels(tmp_path):
    with closing(sqlite3.connect(demo.make_demo_db(tmp_path / "db", 4))) as db:
        daily = plot.load_daily(db)
    fig = plot.plot_daily(daily[daily.date != "2026-01-07"])
    assert len(fig.layout.annotations) == 5
    assert plot.AVG not in fig.to_json()
    temps = [t for t in fig.data if t.name.startswith("睡眠時皮膚温")]
    assert len(temps) == 2 and temps[0].yaxis == temps[1].yaxis
    for trace in fig.data:
        assert trace.mode == "lines+markers"
        assert trace.y[2] is None
        assert trace.connectgaps is False


def test_aggregate():
    import pandas as pd

    utc = pd.to_datetime(
        ["2026-01-01 " + t for t in ["00:01", "00:02", "00:03", "00:25", "00:26"]],
        utc=True,
    )
    rows = pd.DataFrame(
        {
            "time_utc": utc,
            "local_time": utc.tz_localize(None)
            + pd.to_timedelta([2, 2, 2, 2, 1], unit="m"),
            "utc_offset": ["120s"] * 4 + ["60s"],
            "value": [50, 90, 55, 70, 75],
        }
    )
    result = plot.aggregate_heart_rate(rows, "5min")
    assert result.local_time.dt.minute.tolist() == [0, 5, 25, 25]
    assert result[["min", "median", "max"]].values.tolist() == [
        [50, 70, 90],
        [55] * 3,
        [70] * 3,
        [75] * 3,
    ]
    for days, unit in [(2, None), (7, "5分"), (8, "15分")]:
        fig = plot.heart_rate_figure(rows, start="2026-01-01", end=f"2026-01-0{days}")
        if unit:
            assert unit in fig.layout.title.text
            assert fig.data[0].fill == "toself"
            assert all(list(trace.y).count(None) == 2 for trace in fig.data)
        else:
            assert fig.data[0].type == "scattergl"
    assert (
        plot.heart_rate_figure(rows, resolution="raw", end="2026-02-01").data[0].type
        == "scattergl"
    )


def test_heart_rate_by_week_matches_whole_range():
    import datetime as dt

    import pandas as pd

    # Every minute for 20 days, with a 30-minute gap and a time zone change.
    utc = pd.date_range("2026-01-01", "2026-01-21", freq="1min", tz="UTC", inclusive="left")
    utc = utc[(utc < "2026-01-09 03:00") | (utc > "2026-01-09 03:30")]
    offset = pd.Series(["0s"] * len(utc))
    offset[utc >= "2026-01-15"] = "-3600s"
    seconds = offset.str.removesuffix("s").astype(int)
    rows = pd.DataFrame({
        "time_utc": utc,
        "utc_offset": offset,
        "local_time": utc.tz_localize(None) + pd.to_timedelta(seconds, unit="s"),
        "value": (60 + (pd.Series(range(len(utc))) % 37)).astype(float),
    })
    loaded = []

    def load(first, last):
        loaded.append((first, last))
        day = rows.local_time.dt.date
        return rows[(day >= first) & (day <= last)].reset_index(drop=True)

    start, end = dt.date(2026, 1, 1), dt.date(2026, 1, 19)
    whole = plot.heart_rate_figure(load(start, end), start=start, end=end)
    loaded.clear()
    weekly = plot.heart_rate_by_week(load, start, end)
    assert loaded == [(dt.date(2026, 1, 1), dt.date(2026, 1, 7)),
                      (dt.date(2026, 1, 8), dt.date(2026, 1, 14)),
                      (dt.date(2026, 1, 15), dt.date(2026, 1, 19))]
    assert weekly.layout.title.text == whole.layout.title.text
    for a, b in zip(whole.data, weekly.data, strict=True):
        assert list(a.x) == list(b.x) and list(a.y) == list(b.y)
