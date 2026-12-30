from datetime import date
import base64
from email import policy
from email.parser import BytesParser
import json
from unittest.mock import Mock

import pytest

from pha import auth, mail

ADDRESS = "demo@example.org"


def test_identity():
    for verified in (True, False, "true"):
        data = json.dumps(dict(email=ADDRESS, email_verified=verified)).encode()
        payload = base64.urlsafe_b64encode(data).decode().rstrip("=")
        assert auth.verified_email(f"h.{payload}.s") == (ADDRESS if verified is True else None)
    assert auth.verified_email("invalid") is None
    assert auth.has_mail_scope(dict(scope="openid " + auth.GMAIL))
    assert not auth.has_mail_scope(dict(scope=auth.GMAIL + ".other"))
    assert auth.GMAIL not in auth.DEFAULT_SCOPES


def test_delivery(monkeypatch):
    token = dict(email=ADDRESS, scope=auth.GMAIL, access_token="private")
    monkeypatch.setattr(auth, "current_token", lambda p: token)
    post = Mock(return_value=Mock(status_code=200))
    monkeypatch.setattr(mail.requests, "post", post)
    monkeypatch.setattr(mail.report, "render_markdown",
                        lambda s: "# 日次\n\n## 要約\n- 一\n- 二\n- 三\n\n本文")
    sample = dict(date="2026-12-20", sleep=dict(score=86), recovery=dict(score=62))
    parts = mail.content(sample, None, mail.DEFAULT, "", today=date(2026, 12, 20))
    mail.send(None, parts)
    assert post.call_args.args == (mail.ENDPOINT,)
    raw = base64.urlsafe_b64decode(post.call_args.kwargs["json"]["raw"])
    assert b"Subject: =?utf-8?" in raw
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert msg["To"] == msg["From"] == ADDRESS
    assert msg["Subject"] == "健康レポート 12/20（睡眠 86点・回復 62点）"
    assert msg.get_content_type() == "multipart/alternative"
    plain, html = [p.get_content() for p in msg.iter_parts()]
    assert "http://localhost:8501?view=record&date=2026-12-19" in plain
    assert 'href="http://localhost:8501?view=record&amp;date=2026-12-19"' in html
    for code, expected in [(401, "再サインイン"), (403, "gmail.send")]:
        post.return_value.status_code = code
        with pytest.raises(mail.MailError, match=expected):
            mail.send_test(None)


def test_switch_account(monkeypatch):
    token = dict(email=ADDRESS, scope=auth.GMAIL, access_token="private")
    monkeypatch.setattr(auth, "current_token", lambda p: token)
    post = Mock()
    monkeypatch.setattr(mail.requests, "post", post)
    with pytest.raises(mail.MailError):
        mail.send(None, ("subject", "plain", "html"), "other@example.org")
    post.assert_not_called()


def test_mobile_content(monkeypatch):
    monkeypatch.setattr(mail, "access_key", lambda p: "example")
    monkeypatch.setattr(mail, "local_url", lambda: "http://test.local:8501")
    monkeypatch.setattr(mail.report, "render_markdown", lambda s:
        "# 日次\n\n## 要約\n- 一\n\n| 指標 | 値 | 基準 | 差 | 基準の日数 | z |\n|---|---|---|---|---|---|\n| a | 29.8ms | b | c | d | e |")
    sample = dict(date="2026-12-20", sleep=dict(score=86), recovery=dict(score=62))
    _, plain, html = mail.content(sample, None, dict(mail.DEFAULT, mobile=True), "",
                                  today=date(2026, 12, 20))
    assert html.count("test.local:8501?view=record&amp;date=2026-12-19&amp;key=example") == 1
    assert html.index("前日の記録を入力する") < html.index("詳しいデータ")
    assert 'href="http://test.local:8501/?key=example"' in html and html.endswith("ダッシュボードを開く</a></p></div>")
    assert plain.endswith("ダッシュボードを開く\nhttp://test.local:8501/?key=example")
    assert html.count("<th ") == 4 and "基準の日数" not in plain
    assert "white-space:nowrap" in html


def test_summary_on_top_and_stale_notice(monkeypatch):
    monkeypatch.setattr(mail.report, "render_markdown",
                        lambda s, kind="daily": "# 日次\n\n## 要約\n- 要約の行\n\n## 詳細\n本文の表")
    metric = lambda v, b: dict(value=v, baseline=b, delta=None if b is None else v - b, z=None, n=14)
    sample = dict(
        date="2026-12-20",
        sleep=dict(score=86, metrics={"tst_min": metric(422, 371), "sleep_score": metric(86, 79),
                                      "efficiency_pct": metric(98, 94)}),
        recovery=dict(score=45, status="ok", days_needed=0),
        highlights=[dict(metric="hrv", value=17.6, baseline=42.0, z=-1.7)],
        activity=dict(metrics={"exercise_min": metric(123, 38)},
                      exercises=[dict(name="ハイキング")]),
        events=[dict(kind="alcohol", date="2026-12-19", time=None, amount=1, unit="杯")],
        anomalies=[], data_quality=dict(last_sync_utc=None),
    )
    subject, plain, html = mail.content(sample, None, mail.DEFAULT, "", today=date(2026, 12, 22))
    assert subject.endswith("［データ未更新］")
    first = plain.split("――― 詳しいデータ ―――")[0]
    assert "12/20 の朝のまとめ" in first and "睡眠スコア 86点（普段 79点）" in first
    assert "普段より51分長め" in first and "回復スコアは45点で低め" in first
    assert "心拍変動で、かなり低め" in first and "ハイキング" in first and "飲酒" in first
    assert "時期が重なっています" in first and "まだ" not in first
    assert "データが届いていません" in first
    assert "要約の行" not in plain and "本文の表" in plain.split("――― 詳しいデータ ―――")[1]
    assert html.index("朝のまとめ") < html.index("詳しいデータ") < html.index("本文の表")


def test_stale_alert(monkeypatch):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    sent = Mock()
    monkeypatch.setattr(mail, "send", sent)
    monkeypatch.setattr(mail, "dashboard_link", lambda p, c: "http://example.invalid/?key=x")
    last = datetime(2026, 1, 2, 23, 30, tzinfo=UTC)
    mail.stale_alert(None, dict(mail.DEFAULT, enabled=True), last,
                     datetime(2026, 1, 5, 12, tzinfo=UTC), ZoneInfo("America/New_York"))
    subject, plain, html = sent.call_args.args[1]
    assert subject == "［要対応］スマホの同期が止まっています（最終 01/02 18:30）"
    assert "2日12時間" in plain and "01/09 ごろから" in plain
    assert "ダッシュボードを開く" in html
