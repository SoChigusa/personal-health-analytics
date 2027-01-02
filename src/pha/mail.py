"""Optional Gmail delivery to the authenticated user only."""
import base64
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from html import escape
from urllib.parse import urlsplit

import requests

from . import auth, record_page, report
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
    if cfg.get("mobile") and cfg.get("mobile_url") and record_page.port():
        return record_page.link(base, day - timedelta(days=1), access_key(paths or get_paths()))
    link = f"{base}?view=record&date={day - timedelta(days=1)}"
    if cfg.get("mobile"):
        link += "&key=" + access_key(paths or get_paths())
    return link


def dashboard_link(paths, cfg):
    if in_container() and not (cfg.get("mobile") and cfg.get("mobile_url")):
        return None
    base = cfg["dashboard_url"]
    if cfg.get("mobile"):
        base = cfg.get("mobile_url") or local_url()
    validate_url(base)
    if cfg.get("mobile"):
        return f"{base.rstrip('/')}/?key=" + access_key(paths or get_paths())
    return base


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


STYLE = {
    "table": "width:100%;border-collapse:collapse;font-size:13px;word-break:normal",
    "th": "background:#e5f4ef;padding:3px",
    "td": "white-space:nowrap;border:1px solid #bbc;padding:3px",
    "h1": "font-size:19px", "h2": "font-size:17px;color:#17665d", "h3": "font-size:15px",
}


def _drop_lead(md):
    """Remove the report's own three-line summary; the email has its own at the top."""
    head, marker, rest = md.partition("## 要約\n")
    if not marker:
        return md
    return head + rest.partition("\n\n")[2]


def _advice_html(text):
    items, parts = [], []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("- ", "・")):
            items.append(f'<li style="margin:4px 0">{escape(line.lstrip("-・ ").strip())}</li>')
            continue
        if items:
            parts.append('<ul style="margin:6px 0;padding-left:20px">' + "".join(items) + "</ul>")
            items = []
        if line:
            parts.append(f'<p style="margin:6px 0">{escape(line)}</p>')
    if items:
        parts.append('<ul style="margin:6px 0;padding-left:20px">' + "".join(items) + "</ul>")
    return ('<div style="background:#f3f6fb;border-left:4px solid #5b7fb5;padding:8px 12px;margin:12px 0">'
            '<div style="font-weight:bold;color:#2f4f7f">今日の助言（AI）</div>' + "".join(parts)
            + f'<div style="font-size:12px;color:#678">{ADVICE_NOTE}</div></div>')


ADVICE_NOTE = "AI が上の数値から作成した文章です。誤りを含むことがあります。医療的な評価ではありません。"


def _top_html(head, link, label, advice=None):
    parts = [f'<h1 style="font-size:22px;margin:0 0 8px">{escape(head["title"])}</h1>']
    if head["stale"]:
        parts.append('<p style="background:#fff4d6;border-left:4px solid #e0a800;padding:8px;'
                     f'margin:8px 0">{escape(head["stale"])}</p>')
    if head["tiles"]:
        cells = "".join(
            '<td style="width:33%;text-align:center;padding:8px 4px;background:#eef7f4;'
            'border:3px solid white">'
            f'<div style="font-size:12px;color:#456">{escape(t["label"])}</div>'
            f'<div style="font-size:24px;font-weight:bold;color:#17665d;white-space:nowrap">'
            f'{escape(t["value"])}</div>'
            f'<div style="font-size:12px;color:#678;white-space:nowrap">{escape(t["note"])}</div></td>'
            for t in head["tiles"])
        parts.append(f'<table style="width:100%;border-collapse:collapse"><tr>{cells}</tr></table>')
    parts.extend(f'<p style="margin:10px 0">{escape(x)}</p>' for x in head["sentences"])
    if advice:
        parts.append(_advice_html(advice))
    if link:
        parts.append(f'<p><a href="{escape(link)}" style="display:inline-block;padding:12px 16px;'
                     f'background:#17665d;color:white;text-decoration:none;border-radius:6px">'
                     f'{label}</a></p>')
    return "".join(parts)


def _top_plain(head, link, label, advice=None):
    lines = [head["title"]]
    if head["stale"]:
        lines += ["", "※ " + head["stale"]]
    if head["tiles"]:
        lines.append("")
        lines += [f"{t['label']} {t['value']}" + (f"（{t['note']}）" if t["note"] else "")
                  for t in head["tiles"]]
    lines += [""] + head["sentences"]
    if advice:
        lines += ["", "【今日の助言（AI）】", advice.strip(), ADVICE_NOTE]
    if link:
        lines += ["", label, link]
    return "\n".join(lines)


CORRECTION_NOTE = ("先に送ったレポートは、夜中に起きた時点までの睡眠で作っていました。"
                   "その後に再び眠った分を含めて計算し直したものです。")


def content(summary, weekly, cfg, warning, paths=None, today=None, advice=None, correction=False):
    day = date.fromisoformat(summary["date"])
    if today is None:
        from .resources import local_zone
        today = datetime.now(local_zone()).date()
    subject = f"健康レポート {day.month}/{day.day}"
    sections, head = [], None
    if cfg["daily"]:
        head = report.headline(summary, today)
        scores = [f"{label} {summary[key]['score']:.0f}点"
                  for key, label in (("sleep", "睡眠"), ("recovery", "回復"))
                  if summary.get(key, {}).get("score") is not None]
        if scores:
            subject += "（" + "・".join(scores) + "）"
        if head["stale"]:
            subject += "［データ未更新］"
        sections.append(_drop_lead(report.render_markdown(summary)))
    if weekly and cfg["weekly"]:
        sections.append(report.render_markdown(weekly, "weekly"))
    if not sections and not warning:
        return None
    if not sections:
        subject = "Google の再サインイン期限のお知らせ"
        sections.append(report.NOTICE)
    if warning:
        sections.insert(0, warning)
    link = record_link(paths, cfg, day)
    label = "前日の記録を入力する"
    md = compact("\n\n".join(sections))
    html = report.render_html(md).split("<body>", 1)[1].split("</body>", 1)[0]
    for tag, style in STYLE.items():
        html = html.replace(f"<{tag}>", f'<{tag} style="{style}">')
    divider = ('<h2 style="font-size:15px;color:#456;border-top:1px solid #ccd;'
               'padding-top:12px;margin-top:20px">詳しいデータ</h2>')
    if head:
        top_html = _top_html(head, link, label, advice)
        top_plain = _top_plain(head, link, label, advice)
        html = top_html + divider + html
        plain = top_plain + "\n\n――― 詳しいデータ ―――\n\n" + md
    else:
        plain = md
    if link and not head:  # Without the summary, the record button goes at the end.
        html += (f'<p><a href="{escape(link)}" style="display:inline-block;padding:12px 16px;'
                 f'background:#17665d;color:white;text-decoration:none;border-radius:6px">'
                 f'{label}</a></p>')
        plain += f"\n\n{label}\n{link}"
    if dashboard := dashboard_link(paths, cfg):
        html += (f'<p><a href="{escape(dashboard)}" style="display:inline-block;padding:11px 15px;'
                 f'border:1px solid #17665d;color:#17665d;text-decoration:none;border-radius:6px">'
                 f'ダッシュボードを開く</a></p>')
        plain += f"\n\nダッシュボードを開く\n{dashboard}"
    if correction:
        subject = "【訂正】" + subject
        html = ('<p style="background:#fff4d6;border-left:4px solid #e0a800;padding:8px;margin:0 0 12px">'
                f"{escape(CORRECTION_NOTE)}</p>" + html)
        plain = f"※ {CORRECTION_NOTE}\n\n" + plain
    html = ('<div style="max-width:600px;margin:auto;color:#193743;font:16px/1.6 sans-serif">'
            + html + "</div>")
    return subject, plain, html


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


def deliver(paths, summary, weekly, cfg, advice=None, correction=False):
    warning = ""
    expiry = identity(paths).get("refresh_expiry")
    if cfg["expiry"] and expiry:
        remaining = datetime.fromisoformat(expiry) - datetime.now(UTC)
        if timedelta() < remaining <= timedelta(days=1):
            warning = "24時間以内に認可が失効します。pha auth login --with-mail で再サインインしてください。"
    parts = content(summary, weekly, cfg, warning, paths, advice=advice, correction=correction)
    if not parts:
        return "skipped"
    send(paths, parts, cfg.get("account", ""))
    return "success"


DEVICE_DAYS = 7  # Detailed data a Fitbit device keeps before overwriting the oldest.


def stale_alert(paths, cfg, last, now, zone):
    """Ask the user to sync the phone app before the device overwrites unsent data."""
    hours = (now - last).total_seconds() / 3600
    when = last.astimezone(zone)
    loss = (when + timedelta(days=DEVICE_DAYS)).date()
    head = (f"機器のデータが {when:%m/%d %H:%M}（現地）から届いていません（{fmt_hours(hours)}）。"
            "スマホで Google Health アプリを開いて同期してください。")
    lines = [
        head,
        f"機器は詳しいデータをおよそ{DEVICE_DAYS}日分しか保存できず、それを過ぎると古い順に上書きします。"
        f"このままだと {loss:%m/%d} ごろから、まだ送られていないデータが消え始めます（目安）。",
        "iPhone では「設定」→「一般」→「App のバックグラウンド更新」で、アプリがオンになっているか確認してください。",
        "機器を外していた・充電していた場合は、この知らせは無視して構いません。",
    ]
    plain = "\n\n".join(lines)
    html = "".join(f"<p>{escape(line)}</p>" for line in lines)
    link = dashboard_link(paths, cfg)
    if link:
        plain += "\n\nダッシュボード " + link
        html += f'<p><a href="{escape(link)}">ダッシュボードを開く</a></p>'
    send(paths, (f"［要対応］スマホの同期が止まっています（最終 {when:%m/%d %H:%M}）", plain, html),
         cfg.get("account", ""))
    return "success"


def fmt_hours(hours):
    days, rest = divmod(int(hours), 24)
    return f"{days}日{rest}時間" if days else f"{rest}時間"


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
