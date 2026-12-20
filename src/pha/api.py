import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode

import requests


@dataclass
class PageResult:
    request_url: str
    params: dict
    status_code: int
    fetched_at_utc: str
    body: dict


class ApiError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {message}")


def _delay(header, attempt):
    delay = 2 ** attempt
    if header:
        try:
            seconds = int(header)
        except ValueError:
            try:
                seconds = parsedate_to_datetime(header).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                return delay
        return max(delay, seconds)
    return delay


class HealthClient:
    def __init__(self, token_provider: Callable[[], str],
                 session: requests.Session | None = None,
                 base_url="https://health.googleapis.com/v4", *, sleep=None):
        self.token_provider = token_provider
        self.session = session if session is not None else requests.Session()
        self.base_url = base_url.rstrip("/")
        self.sleep = sleep or time.sleep

    def _request(self, path: str, params: dict, *, post=False) -> PageResult:
        url = f"{self.base_url}/users/me/{path}"
        send = self.session.post if post else self.session.get
        payload = {"json" if post else "params": params}
        tokens = [self.token_provider()]
        retries = 0
        while True:
            response = send(
                url, **payload, timeout=30,
                headers={"Authorization": f"Bearer {tokens[-1]}"},
            )
            status = response.status_code
            if status == 401 and len(tokens) == 1:
                tokens.append(self.token_provider())
                continue
            if (status == 429 or 500 <= status < 600) and retries < 5:
                self.sleep(_delay(response.headers.get("Retry-After"), retries))
                retries += 1
                continue
            if status >= 400:
                try:
                    message = str(response.json()["error"]["message"])
                except (KeyError, TypeError, ValueError):
                    message = "Request failed"
                for token in tokens:
                    if token:
                        message = message.replace(token, "[redacted]")
                raise ApiError(status, message)
            query = "?" + urlencode(params) if params and not post else ""
            return PageResult(url + query, params, status,
                              datetime.now(UTC).isoformat(), response.json())

    def _pages(self, path, params, *, post=False):
        while True:
            page = self._request(path, params, post=post)
            yield page
            token = page.body.get("nextPageToken")
            if not token:
                return
            params = {**params, "pageToken": token}

    def list_data_points_pages(
        self, data_type: str, filter: str | None, page_size: int | None = None,
        data_source_family: str | None = None,
    ) -> Iterator[PageResult]:
        params = {"filter": filter, "pageSize": page_size,
                  "dataSourceFamily": data_source_family}
        return self._pages(f"dataTypes/{data_type}/dataPoints",
                           {k: v for k, v in params.items() if v is not None})

    def list_paired_devices_pages(self) -> Iterator[PageResult]:
        return self._pages("pairedDevices", {})

    def list_paired_devices(self) -> dict:
        pages = self.list_paired_devices_pages()
        result = next(pages).body.copy()
        if result.pop("nextPageToken", None):
            devices = list(result.get("pairedDevices", []))
            for page in pages:
                devices.extend(page.body.get("pairedDevices", []))
            result["pairedDevices"] = devices
        return result

    def get_profile(self) -> dict:
        return self._request("profile", {}).body

    def daily_roll_up(self, data_type: str, start: date, end: date,
                      window_days: int = 1, data_source_family: str | None = None
                      ) -> Iterator[PageResult]:
        """Aggregate civil days in [start, end). PageResult.params holds the POST body."""
        def civil(day):
            return {"date": {"year": day.year, "month": day.month, "day": day.day}}

        body = {"range": {"start": civil(start), "end": civil(end)},
                "windowSizeDays": window_days}
        if data_source_family is not None:
            body["dataSourceFamily"] = data_source_family
        return self._pages(f"dataTypes/{data_type}/dataPoints:dailyRollUp", body, post=True)
