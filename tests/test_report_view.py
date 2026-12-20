import pandas as pd

from pha.dashboard import report_view as view


def test_trial_chart_uses_lag_and_skips_missing_and_low_wear():
    history = pd.DataFrame(
        {
            "steps": [10, 0, None, 30, 40, 50, 60],
            "low_wear": [False, False, False, True, False, False, False],
        },
        index=pd.date_range("2026-01-01", periods=7),
    )
    result = {
        "baseline_start": "2026-01-01",
        "start_date": "2026-01-04",
        "end_date": "2026-01-06",
        "lag": 1,
        "outcome": "steps",
        "baseline": {"n": 1, "median": 0},
        "experiment": {"n": 2, "median": 55},
        "difference": None,
        "ci_low": None,
        "ci_high": None,
        "p": None,
    }
    fig = view.trial_chart(history, result)
    assert [list(trace.y) for trace in fig.data] == [[0], [0, 0], [50, 60], [55, 55]]
    assert "歩数" in fig.layout.yaxis.title.text
    assert "p 値 —" in view.statistics(result)
    history["steps"] = float("nan")
    assert view.trial_chart(history, result) is None


def test_report_labels():
    assert view.destination("http://localhost:8080/v1") == "手元で処理"
    assert (
        view.destination("https://localhost.example.org/v1") == "localhost.example.org"
    )
    raw = '{"期間":"昨日","根拠":"睡眠時間（--outcome tst_min --lag 1）。"}'
    assert view.evidence(raw) == "昨日　根拠：睡眠時間。"
