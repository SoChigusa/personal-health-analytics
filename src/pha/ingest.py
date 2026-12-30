"""Import complete list responses, one transaction per fetch."""
import hashlib
import json
import math
import re
import sqlite3
import warnings
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

from .config import Paths, get_paths
from .rawfile import read_page
from .schema import DB_FILENAME, DDL, INTERVALS, SAMPLES, SCHEMA_VERSION

# Table, DataPoint property, and measured fields with units.
TYPES = {
    "heart-rate": ("samples", "heartRate", {"beatsPerMinute": "bpm"}),
    "heart-rate-variability": ("samples", "heartRateVariability", {
        "rootMeanSquareOfSuccessiveDifferencesMilliseconds": "ms",
        "standardDeviationMilliseconds": "ms",
    }),
    "oxygen-saturation": ("samples", "oxygenSaturation", {"percentage": "%"}),
    "respiratory-rate-sleep-summary": ("samples", "respiratoryRateSleepSummary", {
        f"{phase}SleepStats.breathsPerMinute": "breaths/min"
        for phase in ("full", "deep", "light", "rem")
    }),
    "steps": ("intervals", "steps", {"count": "steps"}),
    "distance": ("intervals", "distance", {"millimeters": "mm"}),
    "active-energy-burned": ("intervals", "activeEnergyBurned", {"kcal": "kcal"}),
    "daily-resting-heart-rate": ("daily", "dailyRestingHeartRate", {"beatsPerMinute": "bpm"}),
    "daily-heart-rate-variability": ("daily", "dailyHeartRateVariability", {
        "averageHeartRateVariabilityMilliseconds": "ms",
        "deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds": "ms",
        "nonRemHeartRateBeatsPerMinute": "bpm",
        "entropy": None,  # Discovery does not specify the logarithm base.
    }),
    "daily-oxygen-saturation": ("daily", "dailyOxygenSaturation", {
        f"{stat}Percentage": "%" for stat in ("average", "lowerBound", "upperBound", "standardDeviation")
    }),
    "daily-respiratory-rate": ("daily", "dailyRespiratoryRate", {"breathsPerMinute": "breaths/min"}),
    "daily-sleep-temperature-derivations": ("daily", "dailySleepTemperatureDerivations", {
        "nightlyTemperatureCelsius": "°C",
        "baselineTemperatureCelsius": "°C",
        "relativeNightlyStddev30dCelsius": "°C",
    }),
    "sleep": ("sessions", "sleep", {}),
    "exercise": ("sessions", "exercise", {}),
}


def connect(paths: Paths) -> sqlite3.Connection:
    paths.db_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(paths.db_dir / DB_FILENAME)
    with db:
        db.executescript(DDL)
        db.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    return db


def _utc(value):
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)", value)
    if not match:
        raise ValueError
    base, fraction, zone = match.groups()
    instant = datetime.fromisoformat(base + zone).astimezone(UTC)
    return instant.replace(tzinfo=None).isoformat() + (fraction or "") + "Z"


def _string(value):
    if value is not None and not isinstance(value, str):
        raise ValueError
    return value


def _interval(obj):
    return (_utc(obj["startTime"]), _utc(obj["endTime"]),
            _string(obj.get("startUtcOffset")), _string(obj.get("endUtcOffset")))


def _json(obj):
    if obj is None:
        return None
    if not isinstance(obj, dict):
        raise ValueError
    return json.dumps(obj, ensure_ascii=False)


def _measurements(obj, fields):
    for field, unit in fields.items():
        value = obj
        for part in field.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError):
            continue
        if math.isfinite(number):
            yield field, number, unit


def _point_name(point):
    """The API name, if it identifies the point.

    Some types (observed 2026-12-19: respiratory-rate-sleep-summary) return a
    name with an empty final ID segment (".../dataPoints/"), shared by every
    point; such names cannot be used as keys.
    """
    name = _string(point.get("name"))
    if not name or name.endswith("/"):
        return None
    return name


SLEEP_TABLES = ("sleep_metadata", "sleep_stages", "sleep_short_awakenings")


def _convert(kind, point, fetch_id):
    table, prop, fields = TYPES[kind]
    obj = point[prop]
    if not isinstance(obj, dict):
        raise ValueError
    key = _point_name(point)
    source = _json(point.get("dataSource"))
    children = {}
    if table == "samples":
        sample = obj["sampleTime"]
        times = _utc(sample["physicalTime"]), _string(sample.get("utcOffset"))
    elif table == "daily":
        d = obj["date"]
        times = (date(d["year"], d["month"], d["day"]).isoformat(),)
    else:
        times = _interval(obj["interval"])

    if not key:
        identity = [kind, times[:2 if table == "intervals" else 1], point.get("dataSource")]
        canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        # 96 bits are plenty to tell points apart within one type and keep the
        # identifier short, because it is stored in every row and every index.
        key = hashlib.sha256(canonical.encode()).hexdigest()[:KEY_LENGTH]

    if kind == "sleep":
        meta = obj.get("metadata", {})
        main = meta.get("mainSleep")
        if any(meta.get(k) is not None and not isinstance(meta[k], bool)
               for k in ("mainSleep", "nap", "processed", "manuallyEdited")):
            raise ValueError
        label = None if main is None else ("main" if main else "nap")
        summary = obj.get("summary")
        if not isinstance(obj.get("stages", []), list):
            raise ValueError
        children["sleep_metadata"] = [(
            key, _string(obj.get("type")), main, meta.get("nap"), meta.get("processed"),
            _string(meta.get("stagesStatus")), meta.get("manuallyEdited"),
            _string(obj.get("createTime")), _string(obj.get("updateTime")))]
        children["sleep_short_awakenings"] = [
            (key, i, *_interval(item)) for i, item in enumerate(obj.get("shortAwakenings", []))]
        children["sleep_stages"] = []
        for seq, stage in enumerate(obj.get("stages", [])):
            if not _string(stage["type"]):
                raise ValueError
            children["sleep_stages"].append((key, seq, stage["type"], *_interval(stage)))
    elif kind == "exercise":
        label = _string(obj.get("exerciseType"))
        summary = {k: v for k, v in obj.items() if k != "interval"}
    else:
        rows = [(kind, key, field, *times, value, unit, source, fetch_id)
                for field, value, unit in _measurements(obj, fields)]
        if not rows:
            raise ValueError
        return rows, children
    return [(kind, key, *times, label, _json(summary), source, fetch_id)], children


KEY_LENGTH = 24
NUMBERED = ("samples", "intervals")


def _number(db, table, column, value, cache):
    if value is None:
        return None
    found = cache.get((table, value))
    if found is None:
        db.execute(f"INSERT OR IGNORE INTO {table} ({column}) VALUES (?)", (value,))
        found = db.execute(f"SELECT id FROM {table} WHERE {column}=?", (value,)).fetchone()[0]
        cache[(table, value)] = found
    return found


def _manifests(paths):
    for path in paths.raw_dir.glob("*/*/manifest.json"):
        kind = path.parent.parent.name
        if kind != "_meta":
            yield kind, path.parent, json.loads(path.read_text("utf-8"))


class _InvalidSnapshot(ValueError):
    """A partial conversion cannot safely establish which points disappeared."""


CIVIL_FILTER_MARGIN = timedelta(hours=14)


def _prune(db, kind, table, manifest, fetch_id):
    # Updated rows already carry this fetch_id. Compare UTC without Z so
    # whole seconds sort before fractions, preserving nanosecond precision.
    if table == "daily":
        column = "date"
        start, end = manifest["start"][:10], manifest["end"][:10]
    else:
        field = "time_utc" if table == "samples" else "start_utc"
        column = f"rtrim({field}, 'Z')"
        start_dt = datetime.fromisoformat(manifest["start"])
        if ".civil_" in (manifest.get("filter") or ""):
            # The API applies civil-time filters with each point's own UTC
            # offset, which may differ from the zone the window was built in.
            # Points within the largest possible offset (14 h) of the window
            # start may not have been re-fetched, so never delete them.
            start_dt += CIVIL_FILTER_MARGIN
        start = _utc(start_dt.isoformat())[:-1]
        end = _utc(manifest["end"])[:-1]
    if table in NUMBERED:
        where = f"data_type=? AND {column}>=? AND {column}<? AND fetch_no<>?"
        params = (kind, start, end, _number(db, "fetches", "fetch_id", fetch_id, {}))
    else:
        where = f"data_type=? AND {column}>=? AND {column}<? AND fetch_id<>?"
        params = (kind, start, end, fetch_id)
    if kind == "sleep":
        for child in SLEEP_TABLES:
            db.execute(f"""DELETE FROM {child} WHERE point_key IN
                       (SELECT point_key FROM sessions WHERE {where})""", params)
    return db.execute(f"DELETE FROM {table} WHERE {where}", params).rowcount


def ingest_fetch(db, directory):
    """Import one complete archive in the caller's transaction. Return accepted, skipped, deleted."""
    manifest = json.loads((directory / "manifest.json").read_text("utf-8"))
    if manifest["status"] != "complete":
        raise ValueError("取得未完了")
    return _import_fetch(db, directory.parent.name, directory, manifest)


def _import_fetch(db, kind, directory, manifest):
    table = TYPES[kind][0]
    fetch_id = directory.name
    count = skipped = 0
    cache = {}
    for page in manifest["pages"]:
        body = read_page(directory, page["file"])
        for point in body.get("dataPoints", []):
            try:
                rows, children = _convert(kind, point, fetch_id)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                skipped += 1
                continue
            # A point may have lost fields or stages since a previous fetch.
            key = rows[0][1]
            if table in NUMBERED:
                rows = [(*row[:-2], _number(db, "sources", "json", row[-2], cache),
                         _number(db, "fetches", "fetch_id", row[-1], cache)) for row in rows]
            if len(TYPES[kind][2]) > 1:
                db.execute(f"DELETE FROM {table} WHERE data_type=? AND point_key=?", (kind, key))
            placeholders = ",".join("?" for _ in rows[0])
            db.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({placeholders})", rows)
            for child, records in children.items():
                db.execute(f"DELETE FROM {child} WHERE point_key=?", (key,))
                if records:
                    marks = ",".join("?" for _ in records[0])
                    db.executemany(f"INSERT INTO {child} VALUES ({marks})", records)
            count += 1
    deleted = 0
    if manifest.get("sync"):
        if skipped:
            raise _InvalidSnapshot("同期データの変換失敗")
        deleted = _prune(db, kind, table, manifest, fetch_id)
    db.execute("INSERT OR REPLACE INTO ingested_fetches VALUES (?,?,?,?)",
               (kind, fetch_id, _utc(datetime.now(UTC).isoformat()), count))
    return count, skipped, deleted


ROLLUPS = {"steps": "countSum", "distance": "millimetersSum",
           "active-energy-burned": "kcalSum"}


def ingest_rollup(db, dest, manifest):
    name = manifest["data_type"]
    field = ROLLUPS[name]
    prop = TYPES[name][1]
    db.execute("DELETE FROM api_daily_rollups WHERE data_type=? AND date>=? AND date<?",
               (name, manifest["start"], manifest["end"]))
    for page in manifest["pages"]:
        body = read_page(dest, page["file"])
        for point in body.get("rollupDataPoints", []):
            value = point.get(prop, {}).get(field)
            if value is None:
                continue
            day = date(**point["civilStartTime"]["date"])
            db.execute("INSERT OR REPLACE INTO api_daily_rollups VALUES (?,?,?,?,?,?)",
                       (name, day.isoformat(), field, float(value), dest.name, page["fetched_at_utc"]))


def _short(column):
    return (f"CASE WHEN length({column})=64 AND {column} NOT GLOB '*[^0-9a-f]*' "
            f"THEN substr({column}, 1, {KEY_LENGTH}) ELSE {column} END")


def _migrate_from_3(conn):
    """Shrink the database in place: number repeated text and shorten hashed keys.

    Faster than a rebuild from the raw archives and keeps the stored rows as they are.
    """
    print("データベースを軽量な形式に変換します（数分かかることがあります）")
    conn.executescript(DDL)  # Adds the lookup tables.
    with conn:
        for table, ddl, times in (("samples", SAMPLES, "time_utc, utc_offset"),
                                  ("intervals", INTERVALS, "start_utc, end_utc, start_offset, end_offset")):
            conn.execute("INSERT OR IGNORE INTO sources (json) SELECT DISTINCT source_json FROM "
                         f"{table} WHERE source_json IS NOT NULL")
            conn.execute(f"INSERT OR IGNORE INTO fetches (fetch_id) SELECT DISTINCT fetch_id FROM {table}")
            conn.execute(ddl.format(name=f"{table}_new"))
            conn.execute(f"""INSERT OR REPLACE INTO {table}_new
                SELECT t.data_type, {_short("t.point_key")}, t.field, {times}, t.value, t.unit,
                       s.id, f.id
                FROM {table} t LEFT JOIN sources s ON s.json = t.source_json
                JOIN fetches f ON f.fetch_id = t.fetch_id""")
            conn.execute(f"DROP TABLE {table}")
            conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
        for table in ("daily", "sessions", *SLEEP_TABLES):
            conn.execute(f"UPDATE OR REPLACE {table} SET point_key = {_short('point_key')}")
        for statement in DDL.split(";"):
            if "CREATE INDEX" in statement:
                conn.execute(statement)
        conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
    conn.execute("VACUUM")


def ingest_all(paths: Paths, conn=None, *, force=False) -> dict:
    """Return accepted DataPoint counts by type and a total under 'skipped'."""
    if conn is None:
        with closing(connect(paths)) as db:
            return ingest_all(paths, db, force=force)
    version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    columns = {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
    if version == "3" and "source_json" in columns:
        _migrate_from_3(conn)
    elif int(version) < SCHEMA_VERSION:
        print("スキーマが変わったため再構築します")
        with conn:
            for table in ("samples", "intervals", "daily", "sessions", *SLEEP_TABLES,
                          "api_daily_rollups", "sources", "fetches",
                          "ingested_fetches", "meta"):
                # sync_state is kept: it records what was fetched from the API
                # and cannot be rebuilt from the raw archives.
                # Keep events, suggestions and experiments too: manual entries have no raw archive.
                conn.execute(f"DELETE FROM {table}")
            archives = [(path.parent, json.loads(path.read_text("utf-8")))
                        for path in paths.raw_dir.glob("_rollup/*/*/manifest.json")]
            for dest, manifest in sorted(archives, key=lambda x: (x[1]["started_at_utc"], x[0])):
                if manifest["status"] == "complete":
                    ingest_rollup(conn, dest, manifest)
            conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    elif version != str(SCHEMA_VERSION):
        raise ValueError("未対応のスキーマです")
    counts = Counter(skipped=0)
    done = set(map(tuple, conn.execute("SELECT data_type, fetch_id FROM ingested_fetches")))
    archives = sorted(_manifests(paths), key=lambda item: (item[2].get("started_at_utc", ""), item[1].name))
    for kind, directory, manifest in archives:
        if manifest["status"] != "complete" or (not force and (kind, directory.name) in done):
            continue
        if kind not in TYPES:
            warnings.warn(f"未対応の種別 {kind} をスキップします", stacklevel=2)
            continue
        try:
            with conn:
                count, skipped, _ = _import_fetch(conn, kind, directory, manifest)
        except _InvalidSnapshot as exc:
            warnings.warn(f"{kind} {directory.name} {exc}", stacklevel=2)
            counts["skipped"] += sum(page["n_points"] for page in manifest["pages"])
            continue
        counts[kind] += count
        counts["skipped"] += skipped
    return dict(counts)


def _status(args):
    paths = get_paths()
    raw = Counter(m["status"] for _, _, m in _manifests(paths))
    print(f"原本 complete={raw['complete']} failed={raw['failed']}")
    with closing(connect(paths)) as db:
        print("取り込み済み取得数", db.execute("SELECT count(*) FROM ingested_fetches").fetchone()[0])
        print("同期 種別 最終成功終了UTC 最終実行UTC 取得ID 状態 エラー")
        for row in db.execute("SELECT * FROM sync_state ORDER BY data_type"):
            print(*row)
        print("種別 行数 最古 最新")
        for table, start, end in (("samples", "time_utc", "time_utc"),
                                  ("intervals", "start_utc", "end_utc"),
                                  ("sessions", "start_utc", "end_utc"),
                                  ("daily", "date", "date")):
            # Remove Z before comparison so whole seconds sort before fractions.
            suffix = "" if table == "daily" else "Z"
            query = f"""SELECT data_type, count(*),
                min(rtrim({start}, 'Z')) || ?, max(rtrim({end}, 'Z')) || ?
                FROM {table} GROUP BY data_type ORDER BY data_type"""
            for row in db.execute(query, (suffix, suffix)):
                print(*row)
    return 0


def register(subparsers):
    parser = subparsers.add_parser("ingest")
    parser.add_argument("--force", action="store_true")

    def run(args):
        for kind, count in ingest_all(get_paths(), force=args.force).items():
            print(kind, count)
        return 0

    parser.set_defaults(handler=run)
    subparsers.add_parser("status").set_defaults(handler=_status)
