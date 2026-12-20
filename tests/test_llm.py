import hashlib
import re
import argparse
import json
from unittest.mock import Mock

import pytest
import requests

from pha import llm, report
from pha.config import get_paths


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TEST_KEY", raising=False)
    post = Mock()
    monkeypatch.setattr(requests.Session, "post", post)
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers()
    llm.register(subs)
    report.register(subs)

    def run(cmd):
        args = parser.parse_args(cmd.split())
        return args.handler(args)

    return run, post, get_paths()


SETUP = "llm setup --model demo --base-url http://localhost:11434/v1"


def test_consent(client, monkeypatch, capsys):
    run, post, paths = client
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert run("report daily --llm") == 0
    captured = capsys.readouterr()
    assert "日次レポート" in captured.out and "pha llm setup" in captured.err
    for cmd in (None, SETUP, SETUP + " --yes", "llm disable"):
        if cmd:
            assert run(cmd) == 0
        assert llm.is_enabled(paths) == (cmd == SETUP + " --yes")
        if not llm.is_enabled(paths):
            with pytest.raises(ValueError, match="setup"):
                llm.explain({}, "daily", paths)
    assert not llm.is_enabled(paths)
    post.assert_not_called()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "localhost.example.org"])
def test_status(client, capsys, host):
    run, _, _ = client
    assert run(SETUP.replace("localhost", host) + " --yes") == 0
    capsys.readouterr()
    assert run("llm status") == 0
    assert ("手元で処理" in capsys.readouterr().out) == (host != "localhost.example.org")


@pytest.mark.parametrize("summary", [
    {"sleep": {"metrics": {"hrv": {}}}}, {"date": "users/123"},
    {"date": "a@example.org"}, {"recovery": {"notes": ["https://example.org"]}},
])
def test_reject(client, summary):
    run, post, paths = client
    run(SETUP + " --yes")
    with pytest.raises(ValueError, match="許可外"):
        llm.explain(summary, "daily", paths)
    post.assert_not_called()


def test_key_log_and_filter(client, monkeypatch, capsys):
    run, post, paths = client
    run(SETUP + " --yes --api-key-env TEST_KEY")
    with pytest.raises(ValueError, match="環境変数"):
        llm.explain({}, "weekly", paths)
    post.assert_not_called()
    monkeypatch.setenv("TEST_KEY", "fake-secret")
    post.return_value.status_code = 200
    post.return_value.json.return_value = {
        "choices": [{"message": {"content": "短めです。薬の話。休みましょう。fake-secret"}}]}
    assert run("report weekly --llm") == 0
    output = capsys.readouterr().out
    assert "AI による説明" in output and "短めです。休みましょう。" in output
    assert "除きました" in output and "薬" not in output
    kwargs = post.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Bearer fake-secret"
    assert kwargs["timeout"] == 60 and not kwargs["allow_redirects"]
    log, = (paths.data_dir / "llm_log").glob("*.json")
    assert json.loads(log.read_text())["request"] == kwargs["json"]
    content = kwargs["json"]["messages"][1]["content"]
    assert "データ品質" in content
    assert json.loads(log.read_text())["payload_sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert "fake-secret" not in log.read_text() + output


def test_preview_and_timeout(client, capsys):
    run, post, _ = client
    run(SETUP + " --yes")
    capsys.readouterr()
    assert run("report daily --llm --show-payload") == 0
    preview = json.loads(capsys.readouterr().out)
    assert json.loads(preview["messages"][1]["content"]) == preview["summary"]
    post.assert_not_called()
    post.side_effect = requests.Timeout("private")
    assert run("report daily --llm") == 0
    captured = capsys.readouterr()
    assert "日次レポート" in captured.out
    assert "タイムアウト" in captured.err and "private" not in captured.err


def test_anomaly_value_keys_are_allowed():
    # Every key anomaly.detect can put in "values" must pass the pre-send check.
    from pha import llm
    summary = {"anomalies": [{"start_date": "2026-01-01", "end_date": "2026-01-04",
                              "kind": "sustained", "metrics": ["hrv"], "magnitude": 2.0,
                              "message": "x",
                              "values": {"hrv": {"value": 30.0, "z": -2.0, "peak_date": "2026-01-02"}}},
                             {"start_date": "2026-01-01", "end_date": "2026-01-07",
                              "kind": "level_shift", "metrics": ["rr"], "magnitude": 1.6,
                              "message": "y",
                              "values": {"rr": {"value": 14.0, "previous": 13.0, "z": 1.6,
                                                "direction": "up"}}}]}
    for kind in ("daily", "weekly"):
        llm.build_messages(summary, kind)


def readable(summary, kind):
    before = json.dumps(summary)
    content = llm.build_messages(summary, kind)[1]["content"]
    assert json.dumps(summary) == before
    assert not re.search(r"tst_min|onset|clock|null|missing|caffeine|alcohol|\d+\.\d{3,}", content)
    return json.loads(content)


def test_daily_readable(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    summary = {
        "date": "2026-12-20",
        "sleep": {"metrics": {
            "tst_min": dict(value=422.0, baseline=371, delta=51, n=14),
            report.BED: dict(value=890.0),
            "efficiency_pct": dict(value=91.234, delta=1.234),
        }},
        "recovery": {"score": 86.15853622485298, "metrics": {
            "hrv": dict(value=42.00000000000001, baseline=48, delta=-6, n=28, z=-1.234),
        }},
        "events": [dict(date="2026-12-19", kind="caffeine", amount=200.0),
                   dict(date="2026-12-19", kind="alcohol", amount=2.0)],
        "data_quality": dict(last_sync_utc="2026-12-19T23:15:00Z", missing=[]),
    }
    result = readable(summary, "daily")
    assert result["睡眠"]["睡眠時間"] == {
        "値": "7時間2分", "普段": "6時間11分", "差": "+51分", "基準の日数": "14日"}
    assert result["睡眠"]["就寝時刻・現地"]["値"] == "02:50"
    assert result["睡眠"]["睡眠効率"]["差"] == "+1.2ポイント"
    assert result["回復スコア"] == "86点"
    assert result["回復"]["心拍変動"]["値"] == "42.0ms"
    assert result["回復"]["心拍変動"]["z"] == "-1.2"
    assert result["前日と当日の生活習慣の記録"] == ["12/19 カフェイン 200mg", "12/19 飲酒 2杯"]
    assert result["データ品質"]["最終同期"] == "2026-12-20 08:15（現地）"
    assert result["データ品質"]["欠測の指標"] == "なし"
    summary["events"][0]["note"] = "手書きの内容"
    assert "手書きの内容" not in str(llm.to_readable(summary, "daily"))
    with pytest.raises(ValueError, match="許可外"):
        llm.build_messages(summary, "daily")


def test_weekly_readable():
    result = readable({
        "metrics": {"tst_min": dict(median=422.12345, previous_7=None)},
        "events": {"alcohol": 2},
        "correlations": [dict(description="飲酒量と翌朝の心拍変動", rho=-0.65432, q=0.03456)],
        "data_quality": {"missing": {"hrv": 2}},
    }, "weekly")
    assert "7時間2分" in str(result)
    assert result["今週の生活習慣の記録"] == {"飲酒": "2件"}
    assert result["データ品質"]["欠測の指標"] == ["心拍変動 2日"]
    pair, = result["相関の候補（全期間）"]
    assert pair["順位相関係数（ρ）"] == "-0.65"
    assert pair["補正後の確率（q）"] == "0.03"


@pytest.mark.parametrize("bad", [{"users/123": "値"}, {"指標": ["a@example.org", "値"]}])
def test_check_after_conversion(monkeypatch, bad):
    monkeypatch.setattr(llm, "to_readable", lambda *args, **kwargs: bad)
    with pytest.raises(ValueError, match="許可外"):
        llm.build_messages({}, "daily")
