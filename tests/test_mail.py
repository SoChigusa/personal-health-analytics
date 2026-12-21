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
    parts = mail.content(sample, None, mail.DEFAULT, "")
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
    _, plain, html = mail.content(sample, None, dict(mail.DEFAULT, mobile=True), "")
    assert html.count("test.local:8501?view=record&amp;date=2026-12-19&amp;key=example") == 2
    assert html.count("<th ") == 4 and "基準の日数" not in plain
    assert "white-space:nowrap" in html
