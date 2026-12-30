"""Import history older than the first sync, a little at a time.

The first sync fetches only the last 30 days. This walks backwards from the oldest
stored data in steps, imports whatever the API still holds, and stops for each data
type once a long stretch comes back empty. Progress is kept in
``data/state/backfill.json``, so an interrupted run continues where it stopped.
"""
from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
import os
import time

from . import fetch, ingest

STEP_DAYS = 14
STOP_EMPTY_DAYS = 90
BUDGET_MINUTES = 5


def _state_path(paths):
    return paths.data_dir / "state" / "backfill.json"


def load(paths):
    try:
        return json.loads(_state_path(paths).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _save(paths, state):
    path = _state_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


EARLIEST = {
    "samples": "SELECT min(time_utc) FROM samples WHERE data_type=?",
    "intervals": "SELECT min(start_utc) FROM intervals WHERE data_type=?",
    "daily": "SELECT min(date) FROM daily WHERE data_type=?",
    "sessions": "SELECT min(start_utc) FROM sessions WHERE data_type=?",
}


def _earliest(conn, name):
    value = conn.execute(EARLIEST[ingest.TYPES[name][0]], (name,)).fetchone()[0]
    if not value:
        return None
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _start(conn):
    """Where every type starts walking back: the oldest stored data of any type."""
    found = [t for t in (_earliest(conn, name) for name in fetch.DEFAULT_TYPES) if t]
    if not found:
        return None
    oldest = min(found)
    # Begin at midnight UTC so the first step ends on a clean boundary.
    return oldest.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)


def pending(state):
    return [name for name in fetch.DEFAULT_TYPES if not state.get(name, {}).get("done")]


def run(paths, zone, client, *, budget_minutes=None, emit=lambda *a: None):
    """Fetch older steps until the time budget runs out. Returns (state, fetched_any)."""
    if budget_minutes is None:
        budget_minutes = float(os.getenv("PHA_BACKFILL_MINUTES", BUDGET_MINUTES))
    deadline = time.monotonic() + budget_minutes * 60
    state = load(paths)
    worked = False
    with closing(ingest.connect(paths)) as conn:
        version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        if version != str(ingest.SCHEMA_VERSION):
            ingest.ingest_all(paths, conn)
        start = _start(conn)
        if start is None:
            return state, worked  # Nothing synced yet: the first sync comes first.
        for name in pending(state):
            entry = state.setdefault(name, {"before": start.isoformat(), "empty_days": 0,
                                             "points": 0, "done": False})
            entry.pop("error", None)
            while not entry["done"] and time.monotonic() < deadline:
                end = datetime.fromisoformat(entry["before"])
                begin = end - timedelta(days=STEP_DAYS)
                try:
                    directory = fetch.fetch_range(client, paths, name, begin, end, zone)
                    with conn:
                        count, _, _ = ingest.ingest_fetch(conn, directory)
                except Exception as exc:
                    # Keep only a short description; never exception text from the network.
                    entry["error"] = fetch._error(exc)
                    _save(paths, state)
                    emit(f"{name} 失敗 {entry['error']}")
                    return state, worked
                worked = True
                entry["before"] = begin.isoformat()
                entry["points"] += count
                entry["empty_days"] = 0 if count else entry["empty_days"] + STEP_DAYS
                if count:
                    entry["oldest"] = begin.date().isoformat()
                entry["done"] = entry["empty_days"] >= STOP_EMPTY_DAYS
                entry["checked_until"] = begin.date().isoformat()
                _save(paths, state)
                emit(f"{name} {begin.date()}〜{end.date()} {count}件")
            if not entry["done"]:
                break  # Out of time.
    return state, worked


def summary(state):
    """One line for the settings page and the daily log."""
    if not state:
        return "未開始"
    left = pending(state)
    points = sum(entry.get("points", 0) for entry in state.values())
    checked = min((entry.get("checked_until") for entry in state.values()
                   if entry.get("checked_until")), default=None)
    if not left:
        return f"完了（取り込み {points}件）" if points else "完了（これより前のデータはありませんでした）"
    text = f"進行中（{checked} まで確認、取り込み {points}件）" if checked else "進行中"
    errors = [entry["error"] for entry in state.values() if entry.get("error")]
    return text + (f"　前回の失敗 {errors[0]}" if errors else "")


def register(subparsers, token_provider_factory):
    parser = subparsers.add_parser(
        "backfill", help="初回の同期より前の履歴を、少しずつさかのぼって取り込みます")
    parser.add_argument("--minutes", type=float, default=None,
                        help=f"今回使う時間の上限（分。既定 {BUDGET_MINUTES}）")
    parser.add_argument("--status", action="store_true", help="進み具合だけを表示します")

    def handler(args):
        from .config import get_paths
        from .operation import Busy, exclusive
        from .resources import local_zone
        paths = get_paths()
        if args.status:
            state = load(paths)
            print(summary(state))
            for name, entry in state.items():
                mark = "完了" if entry.get("done") else "進行中"
                print(f"  {name} {mark} {entry.get('checked_until', '—')} まで確認 {entry.get('points', 0)}件")
            return 0
        try:
            with exclusive(paths):
                client = fetch.HealthClient(token_provider_factory(paths))
                state, _ = run(paths, local_zone(), client, budget_minutes=args.minutes, emit=print)
        except Busy:
            print("同期または毎朝の処理を実行中です")
            return 3
        print(summary(state))
        return int(any(entry.get("error") for entry in state.values()))

    parser.set_defaults(handler=handler)
