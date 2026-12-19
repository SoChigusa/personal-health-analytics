"""Synthetic observations in a fixed UTC+09:00 time zone."""

import math
import random
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import mkdtemp

from .config import get_paths
from .plot import AVG, HR, HRV, RMSSD, render
from .schema import DB_FILENAME, DDL


def stamp(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_demo_db(path, days=7, seed=0):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    first = datetime(2026, 1, 5, tzinfo=timezone(timedelta(hours=9)))
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(DDL)
        for i in range(days):
            day = first + timedelta(days=i)
            key = str(day.date())
            for minute in range(1440):
                if 810 <= minute < 855:
                    continue
                now = day + timedelta(minutes=minute)
                t = stamp(now)
                active = 420 <= minute < 1380
                walk = 480 <= minute < 505 or 1060 <= minute < 1100
                bpm = 110 if walk else 74 if active else 55
                bpm += 4 * math.sin(minute / 30) + rng.gauss(0, 3)
                db.execute(
                    "INSERT INTO samples VALUES (?,?,?,?,'32400s',?,?,NULL,'demo')",
                    (HR, t, "beatsPerMinute", t, round(bpm), "bpm"),
                )
                if not active and minute % 5 == 0:
                    db.execute(
                        "INSERT INTO samples VALUES (?,?,?,?,'32400s',?,?,NULL,'demo')",
                        (HRV, t, RMSSD, t, round(rng.uniform(25, 65), 1), "ms"),
                    )
                if active and minute % 5 == 0:
                    steps = rng.randint(380, 540) if walk else rng.randint(0, 55)
                    db.execute(
                        """INSERT INTO intervals VALUES
                               ('steps',?,'count',?,?,'32400s','32400s',?,'steps',NULL,'demo')""",
                        (t, t, stamp(now + timedelta(minutes=5)), steps),
                    )
            cursor = day - timedelta(hours=1)
            db.execute(
                """INSERT INTO sessions VALUES
                       ('sleep',?,?,?,'32400s','32400s','main',NULL,NULL,'demo')""",
                (key, stamp(cursor), stamp(day + timedelta(hours=7))),
            )
            for seq in range(20):
                stage = ["LIGHT", "DEEP", "LIGHT", "REM", "AWAKE"][seq % 5]
                deep = 35 - seq
                length = [30, deep, 32, 55 - deep, 3][seq % 5]
                stop = cursor + timedelta(minutes=length)
                db.execute(
                    "INSERT INTO sleep_stages VALUES (?,?,?,?,?,'32400s','32400s')",
                    (key, seq, stage, stamp(cursor), stamp(stop)),
                )
                cursor = stop
            for kind, field, value, unit in [
                ("resting-heart-rate", "beatsPerMinute", rng.randint(55, 62), "bpm"),
                (HRV, AVG, rng.uniform(40, 50), "ms"),
                ("oxygen-saturation", "averagePercentage", rng.uniform(95, 99), "%"),
                (
                    "respiratory-rate",
                    "breathsPerMinute",
                    rng.uniform(13, 17),
                    "breaths/min",
                ),
                (
                    "sleep-temperature-derivations",
                    "nightlyTemperatureCelsius",
                    rng.uniform(33, 34),
                    "°C",
                ),
                (
                    "sleep-temperature-derivations",
                    "baselineTemperatureCelsius",
                    33.5 + i * 0.01,
                    "°C",
                ),
            ]:
                db.execute(
                    "INSERT INTO daily VALUES (?,?,?,?,?,?,NULL,'demo')",
                    ("daily-" + kind, key, field, key, round(value, 2), unit),
                )
    return path


def register(subparsers):
    parser = subparsers.add_parser("demo")
    parser.add_argument("--cdn", action="store_true")

    def run(args):
        folder = get_paths().output_dir / "demo"
        folder.mkdir(parents=True, exist_ok=True)
        folder = Path(mkdtemp(dir=folder, prefix="run-"))
        print(render(make_demo_db(folder / DB_FILENAME), folder, args.cdn))
        return 0

    parser.set_defaults(handler=run)
