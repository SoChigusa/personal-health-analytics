from unittest.mock import Mock, call

import pytest
import requests

from pha.api import ApiError, HealthClient


def response(status, body, **headers):
    return Mock(status_code=status, headers=headers, json=Mock(return_value=body))


def test_pages():
    session = Mock(spec=requests.Session)
    session.get.side_effect = [response(200, {"nextPageToken": "a+b"}), response(200, {})]
    client = HealthClient(lambda: "secret", session)
    pages = list(client.list_data_points_pages("steps", "x", 25, "family"))
    assert pages[0].params == dict(filter="x", pageSize=25, dataSourceFamily="family")
    assert pages[1].params == {**pages[0].params, "pageToken": "a+b"}
    assert "pageToken=a%2Bb" in pages[1].request_url
    assert "secret" not in pages[1].request_url
    assert session.get.call_args.args[0].endswith("/users/me/dataTypes/steps/dataPoints")


def test_backoff():
    session = Mock(spec=requests.Session)
    session.get.side_effect = [response(429, {}, **{"Retry-After": "6"})] + [
        response(503, {}) for _ in range(5)]
    sleep = Mock()
    with pytest.raises(ApiError, match="503"):
        HealthClient(lambda: "secret", session, sleep=sleep).get_profile()
    assert sleep.call_args_list == [call(n) for n in (6, 2, 4, 8, 16)]
    assert session.get.call_args.args[0].endswith("/users/me/profile")


@pytest.mark.parametrize("status", [200, 401])
def test_refresh_once(status):
    provider = Mock(side_effect=["old", "new"])
    session = Mock(spec=requests.Session)
    session.get.side_effect = [response(401, {}), response(status, {
        "error": {"message": "denied old new"}})]
    client = HealthClient(provider, session)
    if status == 401:
        with pytest.raises(ApiError, match="401.*denied") as caught:
            client.get_profile()
        assert "old" not in str(caught.value) and "new" not in str(caught.value)
    else:
        client.get_profile()
    assert provider.call_count == 2
    assert session.get.call_args.kwargs["headers"]["Authorization"] == "Bearer new"
