"""Local time zone and bundled Google Health data types."""
import json
import os
from datetime import datetime, tzinfo
from importlib.resources import files
from pathlib import Path
from zoneinfo import ZoneInfo


def local_zone() -> ZoneInfo | tzinfo:
    name = os.getenv("TZ", "").lstrip(":")
    if name:
        if Path(name).is_absolute():
            with Path(name).open("rb") as stream:
                return ZoneInfo.from_file(stream, key=name.split("zoneinfo/")[-1])
        return ZoneInfo(name)
    try:
        import tzlocal

        return tzlocal.get_localzone()
    except (ImportError, OSError, LookupError, ValueError, RuntimeError):
        return datetime.now().astimezone().tzinfo


def load_data_types() -> list[dict]:
    table = files("pha").joinpath("data", "data-types.json")
    return json.loads(table.read_text(encoding="utf-8"))
