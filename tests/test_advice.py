import json
from contextlib import closing
from unittest.mock import Mock

import pytest
import requests

from pha import advice, demo, events, ingest, llm, mail, report
from pha.config import get_paths
from pha.schema import DB_FILENAME


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path / "output"))
    paths = get_paths()
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=30)
    return paths


def reply(text):
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": text}}]}
    return response


def enable(paths, url="http://localhost:11434/v1"):
    llm.save_config(paths, dict(base_url=url, model="demo"), True)
    advice.set_enabled(paths, True)


def summary(paths):
    with closing(ingest.connect(paths)) as conn:
        return report.daily_summary(conn)


def test_payload(paths):
    with closing(ingest.connect(paths)) as conn:
        day = report.daily_summary(conn)["date"]
        events.add_event(conn, "alcohol", day, amount=1)
        messages = advice.messages(conn, report.daily_summary(conn))
    assert "睡眠ガイド2023" in messages[0]["content"]
    data = json.loads(messages[1]["content"])
    trend = data["直近2週間の推移（睡眠は起床日、活動はその日の値）"]
    assert trend and all(1 <= len(values) <= advice.TREND_DAYS for values in trend.values())
    assert "02/03" in "".join(trend["歩数"])
    assert "本人のデータで見つかった傾向" in data and data["取り組み中の実験と提案"] == "なし"
    assert "point_key" not in messages[1]["content"]


def test_off_by_default_and_separate_consent(paths, monkeypatch):
    post = Mock()
    monkeypatch.setattr(requests.Session, "post", post)
    assert advice.create(paths, summary(paths)) is None
    with pytest.raises(ValueError):
        advice.set_enabled(paths, True)  # The explanation consent comes first.
    llm.save_config(paths, dict(base_url="http://localhost:11434/v1", model="demo"), True)
    assert not advice.enabled(paths)
    advice.set_enabled(paths, True)
    assert advice.enabled(paths)
    # Changing the model keeps it; changing the destination or turning off drops it.
    llm.save_config(paths, dict(base_url="http://localhost:11434/v1", model="other"), True)
    assert advice.enabled(paths)
    llm.save_config(paths, dict(base_url="http://127.0.0.1:8080/v1", model="other"), True)
    assert not advice.enabled(paths)
    advice.set_enabled(paths, True)
    llm.save_config(paths, llm._load(paths))
    assert not advice.enabled(paths)
    post.assert_not_called()


def test_create_once_per_morning(paths, monkeypatch):
    enable(paths)
    post = Mock(return_value=reply("睡眠は十分です。\n- 今日は軽めの散歩にする（根拠：心拍変動 30ms）"))
    monkeypatch.setattr(requests.Session, "post", post)
    s = summary(paths)
    text = advice.create(paths, s)
    assert text.startswith("睡眠は十分です。")
    assert advice.create(paths, s) == text
    post.assert_called_once()
    sent = post.call_args.kwargs["json"]
    assert sent["model"] == "demo" and len(sent["messages"]) == 2
    assert list((paths.data_dir / "llm_log").iterdir())
    post.return_value = reply("全体として眠れています。")
    assert advice.create(paths, s, refresh=True) == "全体として眠れています。"  # The correction.
    assert advice.load(paths, s["date"]) == "全体として眠れています。"


def test_mail_shows_advice():
    head = dict(title="朝のまとめ", stale=None, tiles=[], sentences=["よく眠れました。"])
    html = mail._top_html(head, None, "", "今朝は順調です。\n- 散歩する（根拠：歩数）")
    assert "今日の助言（AI）" in html and "<li" in html and "散歩する" in html
    plain = mail._top_plain(head, None, "", "今朝は順調です。")
    assert "【今日の助言（AI）】" in plain and mail.ADVICE_NOTE in plain
