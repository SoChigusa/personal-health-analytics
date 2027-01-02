"""Run the morning routine without sending data to an LLM."""
import argparse
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
import json
import os
import sqlite3

from . import advice, anomaly, auth, backfill, fetch, ingest, mail, notify, record_page, report, resources, suggest, sync
from .config import READONLY, get_paths, in_container, storage_writable

LOGIN = "再ログインが必要です：ダッシュボードの「設定」でサインインしてください（端末では pha auth login）"
LABELS = dict(sync="差分同期", daily="日次レポート", weekly="週次レポート",
              suggest="提案の更新", notify="通知", mail="メール", history="過去の履歴の取り込み")
STATUS = dict(success="成功", failed="失敗", skipped="省略", auth_error=LOGIN,
              sent="成功", unavailable="利用不可（通知の手段が見つかりません）",
              disabled="無効", readonly="失敗：" + READONLY, done="完了",
              paused="中断（次回の実行で続けます）",
              waiting="待機（今朝の睡眠データがまだ届いていません。届きしだい送ります）",
              waking="待機（起きたことの確認待ち。睡眠の終了後の歩数が増えしだい送ります）",
              corrected="成功（再び眠った分を含めた訂正版）")
AWAKE_STEPS, AWAKE_MINUTES = 400, 45
CORRECTION_HOURS = 4  # How long after the morning mail a later return to sleep is watched for.


def _wake(summary):
    try:
        return _parse(summary["sleep"]["waketime_local"])
    except (KeyError, TypeError, ValueError):
        return None
STALE_HOURS = 48
_parse = datetime.fromisoformat  # Kept apart from the clock, which tests replace.


def last_data(paths):
    """When the newest heart-rate or step record was measured (UTC), or None."""
    path = paths.db_dir / ingest.DB_FILENAME
    if not path.is_file():
        return None
    # Read only: opening the dashboard must not create a database.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        try:
            newest = conn.execute("""SELECT max(t) FROM (
                SELECT max(time_utc) t FROM samples WHERE data_type='heart-rate'
                UNION ALL SELECT max(end_utc) FROM intervals WHERE data_type='steps')""").fetchone()[0]
        except sqlite3.OperationalError:
            return None
    if not newest:
        return None
    return _parse(newest.replace("Z", "+00:00"))


def stale(paths, now):
    """The newest record's time if nothing newer has arrived for PHA_STALE_HOURS (default 48)."""
    last = last_data(paths)
    hours = float(os.getenv("PHA_STALE_HOURS", STALE_HOURS))
    return last if last and (now - last).total_seconds() >= hours * 3600 else None


def _awake(paths, now):
    """Whether the newest sleep looks like the end of the night, not a short trip out of bed.

    A sleep session reaches the API once the device ends it, so getting up for a few
    minutes in the night can upload the first half of the night on its own. Steps after
    the end tell the two apart: a trip to the bathroom takes far fewer steps than a morning.
    """
    steps = int(os.getenv("PHA_AWAKE_STEPS", AWAKE_STEPS))
    minutes = int(os.getenv("PHA_AWAKE_MINUTES", AWAKE_MINUTES))
    with closing(ingest.connect(paths)) as conn:
        end = conn.execute("SELECT max(end_utc) FROM sessions WHERE data_type='sleep'").fetchone()[0]
        if end is None:
            return True
        walked, elapsed = conn.execute("""SELECT
            (SELECT coalesce(sum(value), 0) FROM intervals
             WHERE data_type='steps' AND field='count' AND start_utc >= ?1),
            (julianday(?2) - julianday(substr(?1, 1, 19))) * 1440""",
            (end, now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S"))).fetchone()
    return walked >= steps and elapsed >= minutes


def _sync(paths, zone, progress=None):
    args = argparse.Namespace(types=fetch.DEFAULT_TYPES, initial_days=30,
                              no_rollup=False, full=False, dry_run=False)
    errors = []

    def record(exc):
        errors.append(getattr(exc, "status_code", None) == 401 or
                      isinstance(exc, auth.AuthError) and
                      any(s in str(exc) for s in ("再ログイン", "認可が無効", "invalid_grant")))

    if not storage_writable(paths):
        return "readonly"
    try:
        code = sync.run_sync(args, paths, zone, lambda p: lambda: auth.get_access_token(p),
                             emit=lambda *args: None, on_error=record, progress=progress)
    except Exception as exc:
        record(exc)
        code = 1
    if code == 3:
        return "busy"
    if code == 2 or any(errors):
        return "auth_error"
    return "failed" if code or errors else "success"


def _history(paths, zone, synced):
    """Import a little older history after the morning's work, never before the mail."""
    try:  # Saved API responses are kept compressed; the first run converts the old ones.
        fetch.compress_archives(paths)
    except OSError:
        pass
    state = backfill.load(paths)
    if state and not backfill.pending(state):
        return "done", backfill.summary(state)
    if synced != "success":
        return "skipped", ""
    client = fetch.HealthClient(lambda: auth.get_access_token(paths))
    state, _ = backfill.run(paths, zone, client)
    failed = any(entry.get("error") for entry in state.values())
    if not backfill.pending(state):
        _prepare_quality(paths)
    # A pause here never fails the morning run: the next run continues where this one stopped.
    return ("paused" if failed else "done" if not backfill.pending(state) else "success",
            backfill.summary(state))


def _prepare_quality(paths):
    """Update the saved data-quality tables so the dashboard opens quickly."""
    try:
        from . import quality
        with closing(ingest.connect(paths)) as conn:
            quality.cached_tables(conn, paths)
    except Exception:
        pass


def _report(paths, kind):
    summarize = report.daily_summary if kind == "daily" else report.weekly_summary
    with closing(ingest.connect(paths)) as conn:
        summary = summarize(conn)
    if summary.get("error") or not summary["date"]:
        raise ValueError("睡眠記録なし")
    target = paths.output_dir / "reports" / f"{kind}-{summary['date']}.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    md = report.render_markdown(summary, kind)
    target.with_suffix(".md").write_text(md, encoding="utf-8")
    target.write_text(report.render_html(md), encoding="utf-8")
    return summary, target


def _message(summary, count):
    scores = []
    for key, label in (("sleep", "睡眠"), ("recovery", "回復")):
        score = summary[key]["score"]
        if score is not None:
            scores.append(f"{label} {score:.0f}点")
    parts = ["・".join(scores) or "日次レポートを作成しました"]
    changes = {}
    for event in summary["anomalies"]:  # daily_summary filters by wake date.
        for key, item in event["values"].items():
            direction = "高め" if item["z"] > 0 else "低め"
            changes[key] = f"{anomaly.NAMES[key]}が{direction}"
    if changes:
        parts.append("普段より：" + "、".join(list(changes.values())[:2]))
    if count:
        parts.append(f"新しい提案 {count}件")
    return "。".join(parts)


def _run(args):
    code, lines = execute(args)
    print(*lines, sep="\n")
    return code


def execute(args):
    from .operation import exclusive, Busy
    paths = get_paths()
    try:
        with exclusive(paths, args.dry_run):
            return _execute(args, paths)
    except Busy:
        return 1, ["同期または毎朝の処理を実行中です"]


def _execute(args, paths):
    zone = resources.local_zone()
    now = datetime.now(UTC)
    today = now.astimezone(zone).date()
    weekly = args.weekly == "always" or (args.weekly == "auto" and today.weekday() == 0)
    enabled = dict(sync=not args.no_sync, daily=True, weekly=weekly, suggest=True,
                   history=not args.no_sync,
                   notify=not in_container() and not args.no_notify and os.getenv("PHA_NOTIFY") != "0")
    try:
        cfg = mail.settings(paths)
    except (auth.AuthError, mail.MailError):
        cfg = None
    enabled["mail"] = cfg is None or cfg["enabled"]
    if args.dry_run:
        return 0, [label + (" 実行予定" if enabled[key] else " 省略")
                   for key, label in LABELS.items()]
    state_path = paths.data_dir / "state" / "daily.json"
    log = paths.data_dir / "logs" / f"daily-{today:%Y%m%d}.log"
    results = {}
    state = dict(last_run_utc=now.isoformat(), stages=results, last_notified_date=None,
                 last_mailed_date=None, waiting_date=None, last_stale_alert_date=None,
                 mailed_wake=None, watch_until=None, last_corrected_date=None)
    wait = getattr(args, "wait_for_today", False)
    lines = []
    try:
        previous = json.loads(state_path.read_text(encoding="utf-8"))
        state["last_mailed_date"] = previous.get("last_mailed_date")
        state["last_notified_date"] = previous.get("last_notified_date")
        state["last_stale_alert_date"] = previous.get("last_stale_alert_date")
        for name in ("mailed_wake", "watch_until", "last_corrected_date"):
            state[name] = previous.get(name)
        if previous.get("waiting_date") == today.isoformat():
            state["waiting_date"] = previous["waiting_date"]  # Until today's report is mailed.
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        results["read_state"] = "failed"
        lines.append("前回の状態の読み込み 失敗")

    week = summary = target = count = None
    for key, label in LABELS.items():
        status, detail = "skipped", ""
        if key == "mail" and not enabled[key]:
            status = "disabled"
        elif key == "notify" and (in_container() or not args.no_notify) and not enabled[key]:
            status = "disabled"
        elif enabled[key]:
            try:
                status = "success"
                if key == "sync":
                    status = _sync(paths, zone)
                    if status == "success":
                        _prepare_quality(paths)
                elif key in ("daily", "weekly"):
                    data, path = _report(paths, key)
                    state[key + "_html"] = str(path)
                    detail = str(path)
                    if key == "daily":
                        summary, target = data, path
                        try:  # Let the record page open without computing anything.
                            record_page.prepare(paths, date.fromisoformat(data["date"]) - timedelta(days=1))
                        except Exception:
                            pass
                    else:
                        week = data
                elif key == "mail":
                    if cfg is not None and results.get("sync") == "success" \
                            and state["last_stale_alert_date"] != today.isoformat() \
                            and (last := stale(paths, now)):
                        # The phone has not uploaded for a while; the regular mail waits for
                        # today's data, so this short notice goes out on its own, once a day.
                        try:
                            mail.stale_alert(paths, cfg, last, now, zone)
                            state["last_stale_alert_date"] = today.isoformat()
                            detail = "同期切れの知らせを送信"
                        except Exception:
                            detail = "同期切れの知らせの送信に失敗"
                    if cfg is None:
                        status = "failed"
                    elif not summary or results["sync"] == "auth_error":
                        status = "skipped"
                    elif wait and summary["date"] < today.isoformat():
                        # The device uploads last night's sleep only after the phone syncs.
                        # Check this before "already mailed": on most mornings the newest
                        # report is yesterday's, which was mailed the day before.
                        status = "waiting"
                        state["waiting_date"] = today.isoformat()
                    elif (wait and summary["date"] == today.isoformat() == state["last_mailed_date"]
                          and state["last_corrected_date"] != summary["date"]
                          and state["mailed_wake"] and (wake := _wake(summary))
                          and wake > _parse(state["mailed_wake"])):
                        # The mail went out after a night-time trip out of bed, and the rest of
                        # the night has arrived since. Send the whole night once, marked as a fix.
                        if not _awake(paths, now):
                            status = "waking"
                        else:
                            tip = None
                            try:
                                tip = advice.create(paths, summary, refresh=True)
                                detail = "助言あり" if tip else ""
                            except Exception:
                                detail = "助言の作成に失敗（まとめだけ送りました）"
                            if mail.deliver(paths, summary, week, cfg, advice=tip,
                                            correction=True) == "success":
                                status = "corrected"
                                state.update(last_corrected_date=summary["date"], watch_until=None,
                                             mailed_wake=summary["sleep"]["waketime_local"])
                            else:
                                status = "skipped"
                    elif summary["date"] <= (state["last_mailed_date"] or ""):
                        status = "skipped"
                    elif wait and not _awake(paths, now):
                        status = "waking"
                        state["waiting_date"] = today.isoformat()
                    else:
                        tip = None
                        try:  # Off unless the user turned on the morning advice.
                            tip = advice.create(paths, summary)
                            detail = "助言あり" if tip else ""
                        except Exception:
                            detail = "助言の作成に失敗（まとめだけ送りました）"
                        status = mail.deliver(paths, summary, week, cfg, advice=tip)
                        if status == "success":
                            state["last_mailed_date"] = summary["date"]
                            if summary["date"] >= today.isoformat():
                                state["waiting_date"] = None
                                hours = float(os.getenv("PHA_CORRECTION_HOURS", CORRECTION_HOURS))
                                state["mailed_wake"] = (summary.get("sleep") or {}).get("waketime_local")
                                state["watch_until"] = (now + timedelta(hours=hours)).isoformat() \
                                    if wait and hours > 0 else None
                elif key == "history":
                    status, detail = _history(paths, zone, results["sync"])
                elif key == "suggest":
                    with closing(ingest.connect(paths)) as conn:
                        count = len(suggest.generate(conn))
                    state["new_suggestions"] = count
                    detail = f"新規 {count}件"
                elif key == "notify":
                    login = results["sync"] == "auth_error"
                    day = summary["date"] if summary else None
                    fresh = day and day != state["last_notified_date"]
                    if login or fresh:
                        parts = [LOGIN] if login else []
                        if fresh:
                            parts.append(_message(summary, count))
                        status = notify.send(f"健康データ {day or today}", "。".join(parts),
                                             open_path=target)
                        if status == "sent" and fresh:
                            state["last_notified_date"] = day
                    else:
                        status = "skipped"
                        detail = "まだ新しい睡眠データがありません" if day else "日次レポートなし"
            except Exception:
                # Never persist exception text from network or database operations.
                status = "failed"
        results[key] = status
        if key == "notify" and status == "disabled":
            lines.append("通知 無効（コンテナ）" if in_container() else "通知 無効（PHA_NOTIFY=0）")
            continue
        lines.append(f"{label} {STATUS[status]} {detail}".rstrip())

    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            for line in lines:
                stream.write(f"{now.isoformat()} {line}\n")
    except OSError:
        results["log"] = "failed"
        lines.append("ログ保存 失敗")
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(state_path)
        lines.append("状態保存 成功")
    except OSError:
        results["state"] = "failed"
        lines.append("状態保存 失敗")
    failed = any(v in ("failed", "readonly") for v in results.values())
    return (2 if results["sync"] == "auth_error" else int(failed)), lines


def register(subparsers):
    parser = subparsers.add_parser("daily", help="朝の同期・レポート作成・提案更新・通知")
    parser.add_argument("--no-sync", action="store_true",
                        help="差分同期を省き、取り込み済みのデータを使います")
    parser.add_argument("--no-notify", action="store_true",
                        help="デスクトップ通知を省きます（メールは別設定）")
    parser.add_argument("--weekly", choices=("auto", "always", "never"), default="auto",
                        help="週次レポートを作る日（auto は現地の月曜日のみ、always は毎回、never は作成なし。既定は auto）")
    parser.add_argument("--dry-run", action="store_true",
                        help="各段階の予定だけを表示します")
    parser.add_argument("--wait-for-today", action="store_true",
                        help="今朝の睡眠データが届いていなければ、メールを送らずに待ちます")
    parser.set_defaults(handler=_run)
