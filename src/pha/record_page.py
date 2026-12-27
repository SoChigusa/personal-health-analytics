"""A lightweight page for recording one day's lifestyle events from a phone.

The morning run prepares what the device data says about the day in advance,
so the page only reads a small file and the events table when it is opened.
"""
from contextlib import closing
from datetime import date, datetime, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
import sqlite3
import threading
from urllib.parse import parse_qs, urlencode, urlsplit

from . import events
from .config import get_paths
from .schema import DB_FILENAME

WEEKDAYS = "月火水木金土日"
CUPS = {0: "なし", 95: "1杯（約95mg）", 190: "2杯", 285: "3杯以上"}
DRINKS = {i: f"{i}杯" + ("以上" if i == 5 else "") for i in range(6)}
STRESS = {i: str(i) for i in range(1, 6)}
KEEP_DAYS = 14
MAX_BODY = 64 * 1024


def port():
    """The port of the record page, or None when it is not enabled."""
    value = os.getenv("PHA_RECORD_PORT", "")
    if not value:
        return None
    if not value.isdigit() or not 1024 <= int(value) <= 65535:
        raise ValueError("PHA_RECORD_PORT は 1024〜65535 の番号で指定してください")
    return int(value)


def link(base, day, key):
    """Point a dashboard address at the record page on the same host."""
    parts = urlsplit(base)
    host = parts.hostname if ":" not in parts.hostname else f"[{parts.hostname}]"
    query = urlencode(dict(date=day.isoformat(), key=key))
    return f"{parts.scheme}://{host}:{port()}/record?{query}"


def _cache_dir(paths):
    return paths.data_dir / "state" / "record"


def facts(db, day):
    """Plain-text lines about the day from the device data (no input needed)."""
    import pandas as pd

    from . import features, fmt, sleep, wear

    modes = features.offsets(db)
    steps = features._activity(db).steps.get(pd.Timestamp(day))
    worn = wear.minutes(db).get(str(day))
    items = features.exercises(db, day, day)
    naps = list(sleep.daily_naps(db, day))
    if pd.Timestamp(day) not in modes and not (items or naps or worn) and pd.isna(steps):
        return dict(synced=False, lines=[], travel=None)
    lines = ["運動　" + features.exercise_text(item) for item in items]
    lines += [f"昼寝　{stamp}から {fmt.duration(minutes)}" for stamp, minutes in naps]
    lines.append(f"合計歩数 {fmt.amount(steps, '歩')}　推定装着時間 {fmt.duration(len(worn) if worn else None)}")
    change = features.transition(modes, day)
    return dict(synced=True, lines=lines, travel=change.replace("→", " → ") if change else None)


def prepare(paths, day):
    """Save the device facts for one day so the page opens without computing them."""
    target = _cache_dir(paths)
    target.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect((paths.db_dir / DB_FILENAME).as_uri() + "?mode=ro", uri=True)) as db:
        data = facts(db, day)
    data["prepared_at"] = datetime.now().astimezone().isoformat(timespec="minutes")
    tmp = target / f"{day}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target / f"{day}.json")
    for old in target.glob("*.json"):
        try:
            if date.fromisoformat(old.stem) < day - timedelta(days=KEEP_DAYS):
                old.unlink()
        except (ValueError, OSError):
            pass


def _cached(paths, day):
    try:
        return json.loads((_cache_dir(paths) / f"{day}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def current(db, day):
    """The saved records of one day, one entry per kind."""
    rows = db.execute("SELECT kind, time, amount, note FROM events WHERE date=? ORDER BY time, id",
                      (day.isoformat(),)).fetchall()
    old = {}
    for kind, at, amount, note in rows:
        item = old.setdefault(kind, dict(amount=None, time=None, note=None))
        if amount is not None:
            item["amount"] = amount if kind == "stress" or item["amount"] is None else item["amount"] + amount
        if at and (item["time"] is None or at > item["time"]):
            item["time"] = at
        if note:
            item["note"] = note if item["note"] is None else item["note"] + "\n" + note
    return old


def changes(old, form):
    """Turn the submitted form into replacements for events.replace_events."""
    def value(name):
        return (form.get(name) or [""])[0].strip()

    def number(name):
        text = value(name)
        return float(text) if text else None

    def clock(name):
        return value(name)[:5] or None  # Some browsers send seconds.

    def previous(kind, field="amount"):
        return old.get(kind, {}).get(field)

    exact = number("caffeine_mg")
    amounts = dict(caffeine=exact if exact is not None else number("caffeine"),
                   alcohol=number("alcohol"), stress=number("stress"))
    times = dict(caffeine=clock("caffeine_time"), alcohol=clock("alcohol_time"),
                 late_meal=clock("late_meal_time"))
    flags = {kind: value(kind) == "1" for kind in ("late_meal", "illness", "travel")}
    note = value("note")
    result = {"note": {"note": note} if note else None}
    for kind, enabled in flags.items():
        result[kind] = dict(old.get(kind, {})) if enabled else None
        if enabled and kind in times:
            result[kind]["time"] = times[kind]
    for kind, amount in amounts.items():
        stamp = times.get(kind, previous(kind, "time"))
        keep = amount is not None or stamp or (kind in old and previous(kind) is None)
        result[kind] = dict(amount=amount, time=stamp, note=previous(kind, "note")) if keep else None
    return result


STYLE = """
body{font:17px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;color:#193743;margin:0;background:#f6f8f8}
main{max-width:560px;margin:auto;padding:14px 16px 40px}
h1{font-size:22px;margin:4px 0 2px}nav{display:flex;justify-content:space-between;margin:6px 0 12px}
nav a{color:#17665d;text-decoration:none;padding:6px 0}
.box{background:white;border-radius:10px;padding:12px 14px;margin:12px 0}
.box h2{font-size:15px;color:#566;margin:0 0 6px}.facts p{margin:2px 0;font-size:15px}
label{display:block;margin:12px 0 4px;font-weight:600}
select,input[type=number],input[type=time],textarea{width:100%;box-sizing:border-box;font-size:17px;
padding:9px;border:1px solid #bcc;border-radius:8px;background:white}
.row{display:flex;gap:10px}.row>*{flex:1}.check{display:flex;align-items:center;gap:10px;font-weight:600;margin:14px 0 4px}
.check input{width:24px;height:24px}.note{font-size:13px;color:#677}
button{width:100%;font-size:18px;padding:14px;margin-top:18px;border:0;border-radius:10px;background:#17665d;color:white}
.ok{background:#e5f4ef;border-radius:10px;padding:10px 14px}.error{background:#fde8e6;border-radius:10px;padding:10px 14px}
"""


def _options(choices, selected):
    html = ['<option value="">未入力</option>']
    for value, text in choices.items():
        mark = " selected" if selected is not None and float(selected) == value else ""
        html.append(f'<option value="{value}"{mark}>{escape(text)}</option>')
    return "".join(html)


def page(paths, day, key, *, saved=False, error=None):
    def nav(offset, text):
        return f'<a href="/record?{urlencode(dict(date=day + timedelta(days=offset), key=key))}">{text}</a>'

    info = _cached(paths, day)
    with closing(sqlite3.connect((paths.db_dir / DB_FILENAME).as_uri() + "?mode=ro", uri=True)) as db:
        old = current(db, day)
    if info is None:
        facts_html = '<p class="note">この日の機器のデータは準備されていません。ダッシュボードで確認できます。</p>'
    elif not info["synced"]:
        facts_html = '<p class="note">まだ同期されていません。</p>'
    else:
        facts_html = "".join(f"<p>{escape(line)}</p>" for line in info["lines"])
        if info.get("travel"):
            facts_html += (f'<p>時差の変化を検出（{escape(info["travel"])}）。'
                           '移動にチェックしなくても分析で扱います。</p>')

    def get(kind, field="amount"):
        return old.get(kind, {}).get(field)

    mg = get("caffeine")
    preset = mg if mg in CUPS else None
    exact = "" if mg is None or mg in CUPS else f"{mg:g}"

    def clock(kind):
        return escape(get(kind, "time") or "")

    def check(kind):
        return " checked" if kind in old else ""

    message = ""
    if saved:
        message = '<p class="ok">保存しました。</p>'
    if error:
        message = f'<p class="error">{escape(error)}</p>'
    title = f"{day.month}/{day.day}（{WEEKDAYS[day.weekday()]}）の記録"
    return f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>{STYLE}</style></head><body><main>
<h1>{title}</h1>
<nav>{nav(-1, "← 前の日")}{nav(1, "次の日 →")}</nav>
{message}
<div class="box facts"><h2>機器のデータから分かったこと（入力不要）</h2>{facts_html}</div>
<form method="post" action="/record?{urlencode(dict(date=day, key=key))}">
<label for="caffeine">カフェイン</label>
<div class="row"><select id="caffeine" name="caffeine">{_options(CUPS, preset)}</select>
<input type="time" name="caffeine_time" value="{clock('caffeine')}" aria-label="最後に飲んだ時刻"></div>
<input type="number" name="caffeine_mg" min="0" step="any" inputmode="decimal" value="{exact}"
 placeholder="mg で入力（任意・杯数より優先）" style="margin-top:6px">
<label for="alcohol">飲酒</label>
<div class="row"><select id="alcohol" name="alcohol">{_options(DRINKS, get('alcohol'))}</select>
<input type="time" name="alcohol_time" value="{clock('alcohol')}" aria-label="最後に飲んだ時刻"></div>
<label class="check"><input type="checkbox" name="late_meal" value="1"{check('late_meal')}>遅い食事</label>
<input type="time" name="late_meal_time" value="{clock('late_meal')}" aria-label="食事の時刻">
<label for="stress">ストレス（1〜5）</label>
<select id="stress" name="stress">{_options(STRESS, get('stress'))}</select>
<label class="check"><input type="checkbox" name="illness" value="1"{check('illness')}>体調不良</label>
<label class="check"><input type="checkbox" name="travel" value="1"{check('travel')}>移動</label>
<label for="note">メモ（任意）</label>
<textarea id="note" name="note" rows="3">{escape(get('note', 'note') or '')}</textarea>
<p class="note">時刻は任意です。最後に飲んだ時刻や食事の時刻を入れると、睡眠との関係の分析に役立ちます。
保存すると、この日の種類ごとの記録を置き換えます。メモは大規模言語モデル（LLM）には送信されません。</p>
<button type="submit">保存</button>
</form></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    paths = None
    server_version = "pha"

    def log_message(self, format, *args):  # Keep the access key out of the logs.
        pass

    def _request(self):
        parts = urlsplit(self.path)
        if parts.path != "/record":
            self._send(404, "<p>見つかりません</p>")
            return None
        query = parse_qs(parts.query)
        key = (query.get("key") or [""])[0]
        from .auth import AuthError
        from .dashboard.access import access_key
        try:
            expected = access_key(self.paths)
        except (AuthError, OSError):
            expected = None
        if not expected or not hmac.compare_digest(expected.encode(), key.encode()):
            self._send(403, "<p>アクセス鍵が必要です。メールのリンクから開いてください。</p>")
            return None
        try:
            day = date.fromisoformat((query.get("date") or [""])[0])
        except ValueError:
            from .resources import local_zone
            day = datetime.now(local_zone()).date() - timedelta(days=1)
        return day, key

    def _send(self, code, body, headers=()):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        request = self._request()
        if request:
            day, key = request
            saved = "saved=1" in urlsplit(self.path).query
            self._send(200, page(self.paths, day, key, saved=saved))

    def do_HEAD(self):  # Some mail apps check a link before opening it.
        request = self._request()
        if request:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

    def do_POST(self):
        request = self._request()
        if not request:
            return
        day, key = request
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._send(413, "<p>入力が長すぎます</p>")
            return
        form = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
        path = self.paths.db_dir / DB_FILENAME
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=30)) as db:
                events.replace_events(db, day.isoformat(), changes(current(db, day), form))
        except (ValueError, sqlite3.Error):
            self._send(400, page(self.paths, day, key, error="保存できませんでした。入力を確かめてください。"))
            return
        target = "/record?" + urlencode(dict(date=day, key=key, saved=1))
        self._send(303, "", [("Location", target)])


def serve(record_port, paths=None, host="0.0.0.0"):
    """Start the record page in a background thread and return the server."""
    handler = type("RecordHandler", (Handler,), dict(paths=paths or get_paths()))
    server = ThreadingHTTPServer((host, record_port), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="record-page").start()
    return server
