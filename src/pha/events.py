"""Manual lifestyle events, grouped by local calendar date."""
import csv
import math
import re
import sys
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from datetime import date as Date
from pathlib import Path
from typing import NamedTuple

import pandas as pd

from . import fmt
from .config import get_paths
from .ingest import connect
from .resources import local_zone


class Kind(NamedTuple):
    name: str
    unit: str | None
    has_amount: bool


KINDS = {
    "caffeine": Kind("カフェイン", "mg", True),
    "alcohol": Kind("飲酒", "杯", True),
    "late_meal": Kind("遅い食事", None, False),
    "exercise_note": Kind("運動のメモ", "分", True),
    "nap_note": Kind("昼寝のメモ", "分", True),
    "travel": Kind("移動（時差の変化を伴わない移動も含む）", None, False),
    "illness": Kind("体調不良", None, False),
    "stress": Kind("ストレス", "点", True),
    "note": Kind("メモ", None, False),
    "custom": Kind("その他", None, False),
}
AUTOMATIC = {"exercise_note", "nap_note"}
AUTO_HELP = "exercise_note / nap_note は通常は不要（機器のデータから自動で取得）"
FIELDS = ("kind", "date", "time", "utc_offset", "amount", "unit", "note", "created_utc")
INSERT = f"INSERT INTO events ({','.join(FIELDS)}) VALUES (?,?,?,?,?,?,?,?)"


def _date(value):
    value = str(value)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("日付は YYYY-MM-DD で指定してください")
    return Date.fromisoformat(value).isoformat()


def _values(kind, date, time, amount, note):
    if kind not in KINDS:
        raise ValueError("未知の種類です")
    if time is not None and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time):
        raise ValueError("時刻は HH:MM で指定してください")
    if kind == "custom" and not (note or "").strip():
        raise ValueError("その他にはメモが必要です")
    if amount is not None:
        amount = float(amount)
        if not KINDS[kind].has_amount or not math.isfinite(amount) or amount < 0:
            raise ValueError("この種類に指定できない量です")
        if kind == "stress" and not 1 <= amount <= 5:
            raise ValueError("ストレスは1〜5で指定してください")
    return kind, _date(date), time, amount, note or None


def add_event(conn, kind, date, time=None, amount=None, note=None, zone=None, *, _batch=False):
    kind, day, time, amount, note = _values(kind, date, time, amount, note)
    now = datetime.now(UTC)
    measured = datetime.fromisoformat(f"{day}T{time or '12:00'}")
    offset = measured.replace(tzinfo=zone or local_zone()).utcoffset()
    with nullcontext() if _batch else conn:
        return conn.execute(INSERT, (
            kind, day, time, f"{int(offset.total_seconds())}s", amount,
            KINDS[kind].unit, note, now.isoformat().replace("+00:00", "Z"),
        )).lastrowid


def remove_event(conn, id, *, _batch=False):
    with nullcontext() if _batch else conn:
        if not conn.execute("DELETE FROM events WHERE id=?", (id,)).rowcount:
            raise ValueError("指定されたIDは存在しません")


def list_events(conn, start=None, end=None, kind=None):
    start = _date(start) if start is not None else "0001-01-01"
    end = _date(end) if end is not None else "9999-12-31"
    if start > end:
        raise ValueError("開始日が終了日より後です")
    if kind is not None and kind not in KINDS:
        raise ValueError("未知の種類です")
    return pd.read_sql_query(
        """SELECT * FROM events WHERE date BETWEEN ? AND ?
           AND (? IS NULL OR kind=?) ORDER BY date,time,id""",
        conn, params=(start, end, kind, kind),
    )


def daily_event_table(conn, start=None, end=None):
    """One row per recorded date. Counts describe records, amounts sum known values."""
    events = list_events(conn, start, end)
    result = pd.DataFrame(index=pd.Index(events.date.unique(), name="date"))
    for kind, spec in KINDS.items():
        rows = events[events.kind == kind]
        groups = rows.groupby("date")
        result[kind + "_count"] = groups.size().reindex(result.index, fill_value=0)
        if spec.has_amount:
            result[kind + "_amount"] = groups.amount.sum(min_count=1)
        if kind in ("caffeine", "alcohol"):
            minutes = rows.time.dropna().map(lambda t: int(t[:2]) * 60 + int(t[3:]))
            result[kind + "_last_clock_min"] = minutes.groupby(rows.date).max()
    return result.reset_index()


def export_events(conn, path):
    with (nullcontext(path) if hasattr(path, "write") else open(path, "w", encoding="utf-8", newline="")) as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        writer.writerows(conn.execute(f"SELECT {','.join(FIELDS)} FROM events ORDER BY id"))


def import_events(conn, path):
    count = 0
    with (nullcontext(path) if hasattr(path, "read") else open(path, encoding="utf-8-sig", newline="")) as stream, conn:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != list(FIELDS):
            raise ValueError("CSVの列が一致しません")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("CSVの列数が一致しません")
            key = _values(row["kind"], row["date"], row["time"] or None,
                          row["amount"] or None, row["note"])
            kind, day, time, amount, note = key
            offset = row["utc_offset"] or None
            created = row["created_utc"]
            if offset and not re.fullmatch(r"-?[0-9]+s", offset):
                raise ValueError("UTCオフセットが不正です")
            if datetime.fromisoformat(created).utcoffset() != timedelta(0):
                raise ValueError("作成日時はUTCで指定してください")
            if (row["unit"] or None) != KINDS[kind].unit:
                raise ValueError("単位が一致しません")
            if conn.execute("""SELECT 1 FROM events WHERE kind=? AND date=?
                               AND time IS ? AND amount IS ? AND note IS ?""", key).fetchone():
                continue
            conn.execute(INSERT, (kind, day, time, offset, amount, KINDS[kind].unit, note, created))
            count += 1
    return count


def _run(args):
    action = args.action
    if action == "kinds":
        print(AUTO_HELP)
        for kind, spec in KINDS.items():
            print(kind, spec.name, "1〜5点" if kind == "stress" else spec.unit or "量なし",
                  "メモ必須" if kind == "custom" else "")
        return 0
    try:
        with closing(connect(get_paths())) as conn:
            if action == "add":
                day = args.date if args.date is not None else datetime.now(local_zone()).date()
                print("追加しました ID", add_event(conn, args.kind, day, args.time,
                                                   args.amount, args.note))
            elif action == "remove":
                remove_event(conn, args.id)
                print("削除しました ID", args.id)
            elif action == "list":
                start, end = args.start, args.end
                if args.days is not None:
                    if args.days < 1 or start is not None or end is not None:
                        raise ValueError("--days は正の整数で、日付範囲と併用できません")
                    end = datetime.now(local_zone()).date()
                    start = end - timedelta(days=args.days - 1)
                elif (start is None) != (end is None):
                    raise ValueError("--start と --end は両方指定してください")
                frame = list_events(conn, start, end, args.kind)
                frame["kind"] = frame.kind.map(lambda k: KINDS[k].name)
                durations = frame.unit.eq("分") & frame.amount.notna()
                frame["amount"] = frame.amount.astype(object)
                frame.loc[durations, "amount"] = frame.loc[durations, "amount"].map(fmt.duration)
                frame.loc[durations, "unit"] = ""
                table = frame[["id", "date", "time", "kind", "amount", "unit", "note"]]
                table.columns = ["ID", "日付", "時刻", "種類", "量", "単位", "メモ"]
                with pd.option_context("display.unicode.east_asian_width", True):
                    print(table.fillna("").to_string(index=False) if len(table) else "記録なし")
            elif action == "export":
                export_events(conn, args.path)
            elif action == "import":
                print(import_events(conn, args.path), "件追加しました")
    except (ValueError, OverflowError, OSError, csv.Error) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    return 0


def register(subparsers):
    parser = subparsers.add_parser("log", help="生活習慣の記録", epilog=AUTO_HELP)
    parser.set_defaults(handler=_run)
    commands = parser.add_subparsers(dest="action", required=True)
    add = commands.add_parser("add")
    add.add_argument("kind", choices=KINDS, help=AUTO_HELP)
    add.add_argument("--date")
    add.add_argument("--time")
    add.add_argument("--amount", type=float)
    add.add_argument("--note")
    listing = commands.add_parser("list")
    listing.add_argument("--days", type=int)
    listing.add_argument("--start")
    listing.add_argument("--end")
    listing.add_argument("--kind", choices=KINDS, help=AUTO_HELP)
    commands.add_parser("remove").add_argument("id", type=int)
    for action in ("export", "import"):
        commands.add_parser(action).add_argument("path", type=Path)
    commands.add_parser("kinds")


def replace_events(conn, day, changes):
    """Replace specified kinds atomically. None clears a kind."""
    if set(changes) - (KINDS.keys() - {"custom"}):
        raise ValueError("置き換えられない種類です")
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        offsets = {}
        for row in list_events(conn, day, day).itertuples():
            if row.kind in changes:
                offsets[row.kind, None if pd.isna(row.time) else row.time] = row.utc_offset
                remove_event(conn, row.id, _batch=True)
        for kind, values in changes.items():
            if values is not None:
                ident = add_event(conn, kind, day, **values, _batch=True)
                offset = offsets.get((kind, values.get("time")))
                if offset is not None:
                    conn.execute("UPDATE events SET utc_offset=? WHERE id=?", (offset, ident))
