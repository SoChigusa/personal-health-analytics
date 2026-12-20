"""UTC minutes with heart rate readings, grouped by observed local day."""

from collections import defaultdict
from datetime import datetime, timedelta


def minutes(conn, start=None, end=None):
    bounds = ""
    params = ()
    if start is not None:
        bounds = "AND time_utc >= ? AND time_utc < ?"
        params = (start.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M"))
    # Keep seconds only when the local midnight can split a UTC minute.
    # Most samples are heart rate. Avoid random primary-key lookups on older databases.
    rows = conn.execute(f"""
        SELECT DISTINCT substr(time_utc,1,16), coalesce(cast(utc_offset AS integer),0),
            CASE WHEN cast(utc_offset AS integer) % 60 THEN substr(time_utc,18,2) END
        FROM samples WHERE likely(data_type='heart-rate') {bounds}
    """, params)
    days = defaultdict(set)
    for stamp, offset, seconds in rows:
        utc = datetime.fromisoformat(stamp + ":00Z")
        local = utc + timedelta(seconds=offset + int(seconds or 0))
        days[local.date().isoformat()].add(int(utc.timestamp() // 60))
    return days
