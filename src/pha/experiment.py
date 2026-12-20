"""Compare planned local calendar periods within one person."""
import json
import sys
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

import pandas as pd

from pha import fmt

from . import correlate, events, features, ingest
from .config import get_paths
from .resources import local_zone

STATUS = {"planned": "予定", "running": "実施中", "finished": "終了", "cancelled": "中止"}


def _now():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def plan(conn, title, intervention, outcome, days=14, lag=1, start=None, hypothesis=None,
         baseline_days=14):
    if not title.strip() or not intervention.strip() or outcome not in features.COLUMNS:
        raise ValueError("題名・やること・指標を確認してください")
    if days < 1 or baseline_days < 1 or lag not in (0, 1):
        raise ValueError("期間は正の整数、指標の遅れは0か1を指定してください")
    first = date.fromisoformat(str(start)) if start is not None else datetime.now(local_zone()).date()
    last = first + timedelta(days=days - 1)
    now = _now()
    with conn:
        return conn.execute("""INSERT INTO experiments
            (title, intervention, outcome, lag, start_date, end_date, hypothesis,
             baseline_days, created_utc, updated_utc) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (title, intervention, outcome, lag, first.isoformat(), last.isoformat(),
             hypothesis, baseline_days, now, now)).lastrowid


def _change(conn, id, status, previous):
    with conn:
        if not conn.execute("""UPDATE experiments SET status=?, updated_utc=?
                WHERE id=? AND status IN (?,?)""", (status, _now(), id, *previous)).rowcount:
            raise ValueError("実験のIDまたは現在の状態を確認してください")


def start(conn, id):
    _change(conn, id, "running", ("planned", None))


def stop(conn, id):
    _change(conn, id, "finished", ("running", None))


def cancel(conn, id):
    _change(conn, id, "cancelled", ("planned", "running"))


def evaluate(conn, id, *, history=None):
    row = conn.execute("""SELECT start_date,end_date,baseline_days,outcome,lag
                          FROM experiments WHERE id=?""", (id,)).fetchone()
    if not row:
        raise ValueError("指定された実験がありません")
    first, last, days, key, lag = row
    begin = date.fromisoformat(first) - timedelta(days=days)
    end = date.fromisoformat(last) + timedelta(days=lag)
    if history is None:
        history = features.build_features(conn)
    data_start = history.index.min()
    table = history.reindex(pd.date_range(begin, end, name="date"))
    # Encode period membership on exposure dates. compare_event checks quality
    # at both ends of the lag and ignores the trailing outcome-only date.
    table["trial_count"] = (table.index >= pd.Timestamp(first)).astype(float)
    table.loc[table.index > pd.Timestamp(last), "trial_count"] = float("nan")
    stats = correlate.compare_event(table, "trial", key, lag)
    stats.pop("kind")
    stats["baseline"] = stats.pop("without")
    stats["experiment"] = stats.pop("with")
    # Convert missing statistics to JSON null, including groups with no data.
    result = json.loads(pd.Series(stats, dtype=object).to_json(double_precision=15))
    result.update(start_date=first, end_date=last, baseline_start=begin.isoformat(),
                  events=events.list_events(conn, first, last).to_dict("records"))
    if result["status"] == "insufficient":
        message = "比較には各期間で有効な測定が5日以上必要です。"
    elif result["ci_low"] <= 0 <= result["ci_high"]:
        message = "差の区間に0が含まれるので、はっきりした違いとは言えません。"
    elif result["p"] >= 0.05:
        message = "並べ替え検定では、はっきりした違いとは言えません。"
    else:
        direction = "高め" if result["difference"] > 0 else "低め"
        message = f"実験期間の中央値は直前より{direction}でした。原因は特定できません。"
    if pd.notna(data_start) and data_start.date() > begin:
        message = (f"データは {data_start.date()} からのため、直前の期間は "
                   f"{result['baseline']['n']} 日分しかありません。" + message)
    result["interpretation"] = message
    with conn:
        conn.execute("UPDATE experiments SET result_json=?,updated_utc=? WHERE id=?",
                     (json.dumps(result, ensure_ascii=False, allow_nan=False), _now(), id))
    return result


def _show(r):
    print(features.FEATURE_LABELS[r["outcome"]], f'{r["lag"]}日後',
          "直前", r["baseline"]["n"], "日、実験", r["experiment"]["n"],
          "日、除外", r["excluded"], "日")
    if r["status"] == "ok":
        unit = features.FEATURE_UNITS[r["outcome"]]
        diff, low, high = [fmt.amount(r[k], unit, True) for k in ("difference", "ci_low", "ci_high")]
        print(f'中央値の差 {diff}、95%区間 [{low}, {high}]、p値 {r["p"]:.3g}')
    print(r["interpretation"])
    for e in r["events"]:
        print(e["date"], events.KINDS[e["kind"]].name, e["note"] or "")


def _run(args):
    if args.action == "outcomes":
        for key, label in features.FEATURE_LABELS.items():
            print(key, label)
        return 0
    try:
        with closing(ingest.connect(get_paths())) as conn:
            if args.action == "plan":
                print("計画しました ID", plan(conn, args.title, args.intervention, args.outcome,
                                           args.days, args.lag, args.start, args.hypothesis))
            elif args.action == "evaluate":
                _show(evaluate(conn, args.id))
            elif args.action in (None, "list"):
                for id, title, status, a, b, task, key in conn.execute(
                        "SELECT id,title,status,start_date,end_date,intervention,outcome FROM experiments"):
                    print(id, title, STATUS[status], a, "〜", b, task, features.FEATURE_LABELS[key])
            else:
                {"start": start, "stop": stop, "cancel": cancel}[args.action](conn, args.id)
                print("更新しました ID", args.id)
    except (ValueError, OverflowError) as exc:
        print("エラー", exc, file=sys.stderr)
        return 1
    return 0


def register(subparsers):
    parser = subparsers.add_parser("experiment", help="生活習慣の試しと振り返り")
    parser.set_defaults(handler=_run)
    commands = parser.add_subparsers(dest="action")
    for name in ("start", "stop", "cancel", "evaluate"):
        commands.add_parser(name).add_argument("id", type=int)
    commands.add_parser("list")
    commands.add_parser("outcomes")
    add = commands.add_parser("plan")
    for name in ("title", "intervention"):
        add.add_argument("--" + name, required=True)
    add.add_argument("--outcome", required=True, choices=features.COLUMNS)
    add.add_argument("--days", type=int, default=14)
    add.add_argument("--lag", type=int, choices=(0, 1), default=1)
    add.add_argument("--start", type=date.fromisoformat)
    add.add_argument("--hypothesis")
