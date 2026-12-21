"""Optional Gmail delivery to the authenticated user only."""
import base64
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from html import escape
from urllib.parse import urlsplit

import requests

from . import auth, report
from .config import get_paths, in_container
from .dashboard.access import access_key, local_url

DEFAULT = dict(enabled=False, daily=True, weekly=True, expiry=False,
               mobile=False, mobile_url="", dashboard_url="http://localhost:8501")
LOGIN = "メール送信を使うには再サインインが必要です。pha auth login --with-mail"
ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


class MailError(Exception):
    """Safe to display."""


def identity(paths):
    try:
        return auth._read(paths.secrets_dir / "token.json")
    except auth.AuthError:
        return {}


def ready(token):
    return auth.has_mail_scope(token) and bool(token.get("email"))


def settings(paths):
    path = paths.secrets_dir / "mail.json"
    cfg = DEFAULT | (auth._read(path) if path.exists() else {})
    if any(type(cfg[k]) is not type(v) for k, v in DEFAULT.items()):
        raise MailError("メール設定を確認してください。")
    return cfg


def save(paths, cfg):
    if cfg["enabled"]:
        token = identity(paths)
        if not ready(token):
            raise MailError(LOGIN)
        validate_url(cfg["dashboard_url"])
        if cfg.get("mobile_url"):
            validate_url(cfg["mobile_url"])
        cfg = dict(cfg, account=token["email"])
    paths.secrets_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    auth._save(paths.secrets_dir / "mail.json", cfg)


def validate_url(url):
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
            or "?" in url or "#" in url or any(c.isspace() for c in url)):
        raise MailError("ダッシュボードの URL を確認してください。")


def record_link(paths, cfg, day):
    if in_container() and not (cfg.get("mobile") and cfg.get("mobile_url")):
        return None
    base = cfg["dashboard_url"]
    if cfg.get("mobile"):
        base = cfg.get("mobile_url") or local_url()
    validate_url(base)
    link = f"{base}?view=record&date={day - timedelta(days=1)}"
    if cfg.get("mobile"):
        link += "&key=" + access_key(paths or get_paths())
    return link


def compact(md):
    lines = []
    for line in md.splitlines():
        if line.startswith("|") and line.count("|") in (7, 10):
            cells = line.strip("|").split("|")
            if len(cells) == 9:
                if cells[0].strip() == "指標":
                    lines.extend(["基準は前7日です。", "", "| 指標 | 値 | 基準 | 差 |"])
                    continue
                cells = [cells[i] for i in (0, 1, 3, 5)]
            line = "|" + "|".join(cells[:4]) + "|"
        lines.append(line)
    return "\n".join(lines)


def content(summary, weekly, cfg, warning, paths=None):
    day = date.fromisoformat(summary["date"])
    subject = f"健康レポート {day.month}/{day.day}"
    sections = []
    if cfg["daily"]:
        scores = [f"{label} {summary[key]['score']:.0f}点"
                  for key, label in (("sleep", "睡眠"), ("recovery", "回復"))
                  if summary[key]["score"] is not None]
        if scores:
            subject += "（" + "・".join(scores) + "）"
        sections.append(report.render_markdown(summary))
    if weekly and cfg["weekly"]:
        sections.append(report.render_markdown(weekly, "weekly"))
    if not sections and not warning:
        return None
    if not sections:
        subject = "Google の再サインイン期限のお知らせ"
        sections.append(report.NOTICE)
    # Move the report's three summary bullets ahead of its title.
    title, marker, rest = sections[0].partition("## 要約\n")
    if marker:
        lead, _, body = rest.partition("\n\n")
        sections[0] = lead + "\n\n" + title + body
    if warning:
        sections.append(warning)
    link = record_link(paths, cfg, day)
    label = "前日の記録を入力する"
    md = compact("\n\n".join(sections))
    html = report.render_html(md).split("<body>", 1)[1].split("</body>", 1)[0]
    for tag, style in {
        "table": "width:100%;border-collapse:collapse;font-size:13px;word-break:normal",
        "th": "background:#e5f4ef;padding:3px",
        "td": "white-space:nowrap;border:1px solid #bbc;padding:3px",
        "h1": "font-size:21px", "h2": "font-size:18px;color:#17665d",
    }.items():
        html = html.replace(f"<{tag}>", f'<{tag} style="{style}">')
    button = ""
    if link:
        button = (f'<p><a href="{escape(link)}" style="display:inline-block;padding:12px;'
                  f'background:#17665d;color:white;text-decoration:none">{label}</a></p>')
        action = f"{label}\n{link}"
        if marker:
            html = html.replace("</ul>", "</ul>" + button, 1)
            md = md.replace("\n\n", "\n\n" + action + "\n\n", 1)
        md += "\n\n" + action
    html = ('<div style="max-width:600px;margin:auto;color:#193743;font:16px/1.6 sans-serif">'
            + html + button + "</div>")
    return subject, md, html


def message(address, subject, plain, html):
    msg = EmailMessage(policy=SMTP)
    msg["From"] = msg["To"] = address
    msg["Date"] = formatdate()
    msg["Subject"] = subject
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    return msg


def send(paths, parts, account=None):
    try:
        token = auth.current_token(paths)
    except auth.AuthError:
        raise MailError(LOGIN) from None
    if not ready(token) or (account is not None and token["email"] != account):
        raise MailError(LOGIN + "。メール設定も確認してください。")
    raw = message(token["email"], *parts).as_bytes()
    try:
        response = requests.post(ENDPOINT, json={"raw": base64.urlsafe_b64encode(raw).decode()},
                                 headers={"Authorization": "Bearer " + token["access_token"]},
                                 timeout=30, allow_redirects=False)
    except requests.RequestException:
        raise MailError("Gmail に接続できません。") from None
    if response.status_code == 401:
        raise MailError(LOGIN)
    if response.status_code == 403:
        raise MailError("Gmail API の有効化と gmail.send の許可を確認してください。")
    if response.status_code != 200:
        raise MailError("メール送信に失敗しました。")


def deliver(paths, summary, weekly, cfg):
    warning = ""
    expiry = identity(paths).get("refresh_expiry")
    if cfg["expiry"] and expiry:
        remaining = datetime.fromisoformat(expiry) - datetime.now(UTC)
        if timedelta() < remaining <= timedelta(days=1):
            warning = "24時間以内に認可が失効します。pha auth login --with-mail で再サインインしてください。"
    parts = content(summary, weekly, cfg, warning, paths)
    if not parts:
        return "skipped"
    send(paths, parts, cfg.get("account", ""))
    return "success"


def send_test(paths):
    cfg = settings(paths) if paths else DEFAULT
    plain = "テストメールです。"
    html = f"<p>{plain}</p>"
    if cfg["mobile"]:
        from .resources import local_zone
        link = record_link(paths, cfg, datetime.now(local_zone()).date())
        if link:
            plain += "\n" + link
            html += f'<a href="{escape(link)}">前日の記録を入力する</a>'
    send(paths, ("健康レポートのテスト", plain, html), cfg.get("account") if cfg["mobile"] else None)


def _run(args):
    paths = get_paths()
    try:
        cfg = settings(paths)
        if args.action == "test":
            send_test(paths)
            print("テストメールを送信しました。")
            return 0
        if args.action != "status":
            cfg["enabled"] = args.action == "enable"
            save(paths, cfg)
        print("メール", "有効" if cfg["enabled"] else "無効")
        token = identity(paths)
        print("gmail.send", "許可あり" if auth.has_mail_scope(token) else "許可なし")
        if not ready(token):
            print(LOGIN)
        return 0
    except MailError as exc:
        print(exc)
    except (OSError, ValueError, auth.AuthError):
        print("メール設定を確認してください。")
    return 1


def register(subparsers):
    parser = subparsers.add_parser("mail", help="本人宛てのメール送信")
    parser.add_argument("action", choices=("status", "enable", "disable", "test"))
    parser.set_defaults(handler=_run)
