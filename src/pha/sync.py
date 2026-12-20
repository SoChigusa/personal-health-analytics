"""Incremental synchronization of archived Google Health data."""
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import fetch, ingest
from .config import get_paths
from .schema import DB_FILENAME

OVERLAP_DAYS = {"sample": 1, "interval": 1, "daily": 3, "session": 3}


def _window(kind, previous, now, zone, days):
    start = (datetime.fromisoformat(previous) - timedelta(days=OVERLAP_DAYS[kind])
             if previous else now - timedelta(days=days))
    if kind in ("daily", "session"):
        tomorrow = now.astimezone(zone).date() + timedelta(days=1)
        return (datetime.combine(start.astimezone(zone).date(), time.min, zone),
                datetime.combine(tomorrow, time.min, zone))
    return start, now


def _history(paths):
    path = paths.db_dir / DB_FILENAME
    if not path.exists():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_state'").fetchone():
            return {}
        return dict(db.execute("SELECT data_type,last_success_end_utc FROM sync_state"))


def _record(db, name, now, fetch_id, end=None, error=None):
    db.execute("""
        INSERT INTO sync_state VALUES (?,?,?,?,?,?)
        ON CONFLICT(data_type) DO UPDATE SET
            last_success_end_utc=coalesce(excluded.last_success_end_utc, last_success_end_utc),
            last_run_utc=excluded.last_run_utc, last_fetch_id=excluded.last_fetch_id,
            last_status=excluded.last_status, last_error=excluded.last_error
        """, (name, end.astimezone(UTC).isoformat() if end else None, now.isoformat(),
              fetch_id, "success" if end else "failed", error))


ROLLUPS = ingest.ROLLUPS


def _rollup(client, paths, db, name, start, end):
    manifest = dict(data_type=name, start=start.isoformat(), end=end.isoformat(),
                    method="POST", request_bodies=[])

    def pages():
        cursor = start
        while cursor < end:
            stop = min(cursor + timedelta(days=90), end)
            for page in client.daily_roll_up(name, cursor, stop):
                manifest["request_bodies"].append(page.params)
                yield page
            cursor = stop

    dest = fetch._archive(paths.raw_dir / "_rollup" / name, manifest, pages(),
                          "rollupDataPoints")
    with db:
        ingest.ingest_rollup(db, dest, manifest)


def register(subparsers, token_provider_factory):
    parser = subparsers.add_parser("sync")
    parser.add_argument("--types", type=lambda s: [v.strip() for v in s.split(",")],
                        default=fetch.DEFAULT_TYPES)
    parser.add_argument("--initial-days", type=int, default=30)
    parser.add_argument("--tz")
    parser.add_argument("--no-rollup", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--dry-run", action="store_true")

    def run(args):
        if args.initial_days < 1:
            parser.error("初回期間は1日以上にしてください")
        try:
            zone = ZoneInfo(args.tz) if args.tz else fetch._local_zone()
        except (ZoneInfoNotFoundError, ValueError):
            parser.error("不明なタイムゾーン")
        paths = get_paths()
        return run_sync(args, paths, zone, token_provider_factory)

    parser.set_defaults(handler=run)


def run_sync(args, paths, zone, token_provider_factory, *, emit=print, on_error=None, progress=None):
    from .operation import exclusive, Busy
    try:
        with exclusive(paths, args.dry_run):
            return _run_sync(args, paths, zone, token_provider_factory, emit=emit, on_error=on_error, progress=progress)
    except Busy:
        emit("同期または毎朝の処理を実行中です")
        return 3


def _run_sync(args, paths, zone, token_provider_factory, *, emit=print, on_error=None, progress=None):
    now = datetime.now(UTC)
    history = {} if args.full else _history(paths)
    if args.dry_run:
        return synchronize(args, paths, now, zone, history, emit=emit)
    with closing(ingest.connect(paths)) as db:
        if db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != str(ingest.SCHEMA_VERSION):
            ingest.ingest_all(paths, db)
        client = fetch.HealthClient(token_provider_factory(paths))
        return synchronize(args, paths, now, zone, history, db, client, emit, on_error, progress)


def synchronize(args, paths, now, zone, history, db=None, client=None, emit=print, on_error=None, progress=None):
    failed = False
    for name in dict.fromkeys(args.types):
        succeeded = False
        fetch_id = None
        try:
            if name not in ingest.TYPES:
                raise fetch._FilterError("取り込み未対応")
            info = fetch.type_info(name)
            start, end = _window(info["kind"], history.get(name), now, zone, args.initial_days)
            if args.dry_run:
                emit(name, start.isoformat(), end.isoformat(),
                      fetch.build_time_filter(info, start, end, zone))
                continue
            directory = fetch.fetch_range(client, paths, name, start, end, zone, sync=True)
            fetch_id = directory.name
            with db:
                count, _, deleted = ingest.ingest_fetch(db, directory)
                _record(db, name, now, fetch_id, end)
            succeeded = True
            emit(f"{name} 成功 {count}件 削除 {deleted}件")
        except Exception as exc:
            if on_error:
                on_error(exc)
            failed = True
            error = fetch._error(exc)
            if db is not None:
                with db:
                    _record(db, name, now, getattr(exc, "fetch_id", fetch_id), error=error)
            emit(f"{name} 失敗 {error}")
        if progress:
            progress(name, "失敗" if not succeeded else "成功")
    if not args.no_rollup:
        for name in ROLLUPS:
            if name not in args.types:
                continue
            try:
                start, end = _window("daily", history.get(name), now, zone, args.initial_days)
                if args.dry_run:
                    emit(name, "dailyRollUp", start.date(), end.date())
                else:
                    _rollup(client, paths, db, name, start.date(), end.date())
            except Exception as exc:
                if on_error:
                    on_error(exc)
                emit(f"警告 {name} 日別集計の取得失敗 {fetch._error(exc)}")
                if progress:
                    progress(name, "日別集計の取得失敗")
    return int(failed)
