import gzip
import json
import os
import re
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .api import ApiError, HealthClient
from .auth import AuthError
from . import resources
from .config import Paths, get_paths
from .rawfile import read_page

DEFAULT_TYPES = [
    "heart-rate", "daily-resting-heart-rate", "heart-rate-variability",
    "daily-heart-rate-variability", "sleep", "steps", "distance", "exercise",
    "oxygen-saturation", "daily-oxygen-saturation", "daily-respiratory-rate",
    "respiratory-rate-sleep-summary", "daily-sleep-temperature-derivations",
    "active-energy-burned",
]
# Request at most one day per query for point and interval data. Observed
# 2026-12-20: a multi-day steps query spread over several pages lost points
# (12/08 came back empty; a one-day query and the API's daily roll-up agree
# with each other). Override per type here if needed.
CHUNK_DAYS = {}
DEFAULT_CHUNK_DAYS = {"sample": 1, "interval": 1}
# The API returns only 50 points per page when pageSize is omitted (observed
# 2026-12-19). Request the documented maximum: 10,000, or 25 for sleep/exercise.
PAGE_SIZE = {"sleep": 25, "exercise": 25}
DEFAULT_PAGE_SIZE = 10000


class _FilterError(ValueError):
    pass


def build_time_filter(type_info: dict, start: datetime, end: datetime, tz) -> str:
    field = type_info["filter_time_field"]
    if not field:
        raise _FilterError("一覧取得非対応")
    if field == "electrocardiogram.interval.start_time":
        raise _FilterError("心電図は終了時刻の指定に非対応")
    if start.utcoffset() is None or end.utcoffset() is None:
        raise _FilterError("タイムゾーンが必要です")
    if start.astimezone(UTC) >= end.astimezone(UTC):
        raise _FilterError("終了は開始より後にしてください")
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz

    def format_time(value):
        local = value.astimezone(zone)
        if type_info["kind"] == "daily" or field.endswith(".date"):
            return local.date().isoformat()
        if field.split(".")[-1].startswith("civil_"):
            if local.time() == time.min:
                return local.date().isoformat()
            return local.replace(tzinfo=None).isoformat()
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    return f'{field} >= "{format_time(start)}" AND {field} < "{format_time(end)}"'


def _save(path, body):
    temp = path.with_suffix(".tmp")
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(temp, "wt", encoding="utf-8") as stream:
        json.dump(body, stream, ensure_ascii=False)
    temp.replace(path)


def compress_archives(paths, *, limit=None):
    """Compress saved API responses in place. The content stays byte-for-byte recoverable.

    Returns the number of pages compressed. Safe to stop at any point: a page is
    written compressed, the manifest is updated, and only then is the original removed.
    """
    done = 0
    for manifest_path in sorted(paths.raw_dir.glob("*/*/manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        directory, changed = manifest_path.parent, False
        for page in manifest.get("pages", []):
            name = page.get("file", "")
            source = directory / name
            if not name.endswith(".json") or not source.exists():
                continue
            target = directory / (name + ".gz")
            temp = target.with_suffix(".tmp")
            with source.open("rb") as raw, gzip.open(temp, "wb") as packed:
                while chunk := raw.read(1 << 20):
                    packed.write(chunk)
            temp.replace(target)
            page["file"] = target.name
            changed = True
            done += 1
        if changed:
            _save(manifest_path, manifest)
            for page in manifest["pages"]:
                (directory / page["file"].removesuffix(".gz")).unlink(missing_ok=True)
        if limit is not None and done >= limit:
            break
    return done


def _error(exc):
    if isinstance(exc, (ApiError, AuthError, _FilterError)):
        return str(exc)
    if isinstance(exc, OSError) and exc.filename:
        return f"{type(exc).__name__}: {exc.filename}"
    return type(exc).__name__


def _archive(directory, manifest, pages, key):
    now = datetime.now(UTC)
    fetch_id = now.strftime("%Y%m%dT%H%M%S%fZ-") + uuid4().hex
    dest = directory / fetch_id
    dest.mkdir(parents=True)
    manifest.update(fetch_id=fetch_id, started_at_utc=now.isoformat(),
                    pages=[], status="failed", error=None)
    try:
        for index, page in enumerate(pages, 1):
            filename = f"page-{index:04d}.json.gz"
            _save(dest / filename, page.body)
            manifest["pages"].append(dict(
                file=filename, request_url=page.request_url,
                status_code=page.status_code, fetched_at_utc=page.fetched_at_utc,
                n_points=len(page.body.get(key, [])),
            ))
        manifest["status"] = "complete"
    except Exception as exc:
        manifest["error"] = _error(exc)
        count = sum(page["n_points"] for page in manifest["pages"])
        exc.saved_count = count
        exc.fetch_id = fetch_id
        exc.add_note(f"取得記録 {dest}")
        raise
    finally:
        manifest["finished_at_utc"] = datetime.now(UTC).isoformat()
        _save(dest / "manifest.json", manifest)
    return dest


def type_info(data_type):
    table = resources.load_data_types()
    info = next((row for row in table if row["id"] == data_type), None)
    if info is None:
        raise _FilterError("未知の種別 ID")
    return info


def fetch_range(client: HealthClient, paths: Paths, data_type: str,
                start: datetime, end: datetime, tz, *, sync=False) -> Path:
    if not re.fullmatch(r"[a-z0-9-]+", data_type):
        raise _FilterError("不正な種別 ID")
    manifest = dict(data_type=data_type, filter=None, start=start.isoformat(),
                    end=end.isoformat(), tz=str(tz))

    if sync:
        manifest["sync"] = True

    def pages():
        info = type_info(data_type)
        manifest["filter"] = build_time_filter(info, start, end, tz)
        page_size = PAGE_SIZE.get(data_type, DEFAULT_PAGE_SIZE)
        days = CHUNK_DAYS.get(data_type, DEFAULT_CHUNK_DAYS.get(info["kind"]))
        if not days:
            yield from client.list_data_points_pages(data_type, manifest["filter"], page_size)
            return
        if days < 1:
            raise _FilterError("分割日数は1以上にしてください")
        cursor = start.astimezone(UTC)
        stop = end.astimezone(UTC)
        while cursor < stop:
            limit = min(cursor + timedelta(days=days), stop)
            condition = build_time_filter(info, cursor, limit, tz)
            yield from client.list_data_points_pages(data_type, condition, page_size)
            cursor = limit

    return _archive(paths.raw_dir / data_type, manifest, pages(), "dataPoints")


def _local_zone():
    return resources.local_zone()


def register(subparsers, token_provider_factory):
    fetch = subparsers.add_parser("fetch")
    fetch.add_argument("--days", type=int, default=7)
    fetch.add_argument("--start", type=date.fromisoformat)
    fetch.add_argument("--end", type=date.fromisoformat, help="終了日（含まない）")
    fetch.add_argument("--types", type=lambda s: [v.strip() for v in s.split(",")],
                       default=DEFAULT_TYPES)
    fetch.add_argument("--tz")

    def run(args):
        try:
            zone = ZoneInfo(args.tz) if args.tz else _local_zone()
        except (ZoneInfoNotFoundError, ValueError):
            fetch.error("不明なタイムゾーン")
        last = args.end or datetime.now(zone).date() + timedelta(days=1)
        first = args.start or last - timedelta(days=args.days)
        if first >= last:
            fetch.error("終了日は開始日より後にしてください")
        start = datetime.combine(first, time.min, zone)
        end = datetime.combine(last, time.min, zone)
        paths = get_paths()
        client = HealthClient(token_provider_factory(paths))
        failed = False
        for name in args.types:
            try:
                dest = fetch_range(client, paths, name, start, end, zone)
                record = json.loads((dest / "manifest.json").read_text("utf-8"))
                count = sum(page["n_points"] for page in record["pages"])
                print(f"{name} 成功 {count}件 {dest}")
            except Exception as exc:
                failed = True
                count = getattr(exc, "saved_count", 0)
                print(f"{name} 失敗 保存済み {count}件 {_error(exc)}")
        return int(failed)

    def devices(args):
        paths = get_paths()
        client = HealthClient(token_provider_factory(paths))
        try:
            dest = _archive(paths.raw_dir / "_meta", {"data_type": "pairedDevices"},
                            client.list_paired_devices_pages(), "pairedDevices")
            for page in json.loads((dest / "manifest.json").read_text("utf-8"))["pages"]:
                print(json.dumps(read_page(dest, page["file"]), ensure_ascii=False))
        except Exception as exc:
            print(f"機器一覧の取得失敗 {_error(exc)}")
            return 1
        return 0

    fetch.set_defaults(handler=run)
    subparsers.add_parser("devices").set_defaults(handler=devices)
