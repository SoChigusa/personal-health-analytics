"""Import complete list responses, one transaction per fetch."""
import hashlib
import json
import math
import re
import sqlite3
import warnings
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime

from .config import Paths, get_paths
from .schema import DB_FILENAME, DDL, SCHEMA_VERSION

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
        db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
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


def _convert(kind, point, fetch_id):
    table, prop, fields = TYPES[kind]
    obj = point[prop]
    if not isinstance(obj, dict):
        raise ValueError
    key = _point_name(point)
    if not key:
        canonical = json.dumps(point, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        key = hashlib.sha256(canonical.encode()).hexdigest()
    source = _json(point.get("dataSource"))
    stages = []
    if table == "samples":
        sample = obj["sampleTime"]
        times = _utc(sample["physicalTime"]), _string(sample.get("utcOffset"))
    elif table == "daily":
        d = obj["date"]
        times = (date(d["year"], d["month"], d["day"]).isoformat(),)
    else:
        times = _interval(obj["interval"])

    if kind == "sleep":
        main = obj.get("metadata", {}).get("mainSleep")
        if main is not None and not isinstance(main, bool):
            raise ValueError
        label = None if main is None else ("main" if main else "nap")
        summary = obj.get("summary")
        if not isinstance(obj.get("stages", []), list):
            raise ValueError
        for seq, stage in enumerate(obj.get("stages", [])):
            if not _string(stage["type"]):
                raise ValueError
            stages.append((key, seq, stage["type"], *_interval(stage)))
    elif kind == "exercise":
        label = _string(obj.get("exerciseType"))
        summary = {k: v for k, v in obj.items() if k != "interval"}
    else:
        rows = [(kind, key, field, *times, value, unit, source, fetch_id)
                for field, value, unit in _measurements(obj, fields)]
        if not rows:
            raise ValueError
        return rows, stages
    return [(kind, key, *times, label, _json(summary), source, fetch_id)], stages


def _manifests(paths):
    for path in paths.raw_dir.glob("*/*/manifest.json"):
        kind = path.parent.parent.name
        if kind != "_meta":
            yield kind, path.parent, json.loads(path.read_text("utf-8"))


def _import_fetch(db, kind, directory, manifest):
    table = TYPES[kind][0]
    fetch_id = directory.name
    count = skipped = 0
    for page in manifest["pages"]:
        body = json.loads((directory / page["file"]).read_text("utf-8"))
        for point in body.get("dataPoints", []):
            try:
                rows, stages = _convert(kind, point, fetch_id)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                skipped += 1
                continue
            # A named point may have lost fields or stages since a previous fetch.
            key = rows[0][1]
            if _point_name(point) and table != "sessions":
                db.execute(f"DELETE FROM {table} WHERE data_type=? AND point_key=?", (kind, key))
            placeholders = ",".join("?" for _ in rows[0])
            db.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({placeholders})", rows)
            if kind == "sleep":
                db.execute("DELETE FROM sleep_stages WHERE point_key=?", (key,))
                db.executemany("INSERT OR REPLACE INTO sleep_stages VALUES (?,?,?,?,?,?,?)", stages)
            count += 1
    db.execute("INSERT OR REPLACE INTO ingested_fetches VALUES (?,?,?,?)",
               (kind, fetch_id, _utc(datetime.now(UTC).isoformat()), count))
    return count, skipped


def ingest_all(paths: Paths, conn=None, *, force=False) -> dict:
    """Return accepted DataPoint counts by type and a total under 'skipped'."""
    if conn is None:
        with closing(connect(paths)) as db:
            return ingest_all(paths, db, force=force)
    counts = Counter(skipped=0)
    done = set(map(tuple, conn.execute("SELECT data_type, fetch_id FROM ingested_fetches")))
    archives = sorted(_manifests(paths), key=lambda item: (item[2].get("started_at_utc", ""), item[1].name))
    for kind, directory, manifest in archives:
        if manifest["status"] != "complete" or (not force and (kind, directory.name) in done):
            continue
        if kind not in TYPES:
            warnings.warn(f"未対応の種別 {kind} をスキップします", stacklevel=2)
            continue
        with conn:
            count, skipped = _import_fetch(conn, kind, directory, manifest)
        counts[kind] += count
        counts["skipped"] += skipped
    return dict(counts)


def _status(args):
    paths = get_paths()
    raw = Counter(m["status"] for _, _, m in _manifests(paths))
    print(f"原本 complete={raw['complete']} failed={raw['failed']}")
    with closing(connect(paths)) as db:
        print("取り込み済み取得数", db.execute("SELECT count(*) FROM ingested_fetches").fetchone()[0])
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
