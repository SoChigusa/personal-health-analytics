import pytest

from pha.fmt import duration


@pytest.mark.parametrize(
    "minutes,expected",
    [
        (0, "0分"),
        (59, "59分"),
        (59.6, "1時間"),
        (60, "1時間"),
        (61, "1時間1分"),
        (120, "2時間"),
        (-82, "-1時間22分"),
        (None, "—"),
        (float("nan"), "—"),
        (-60.5, "-1時間1分"),
    ],
)
def test_duration(minutes, expected):
    assert duration(minutes) == expected
    assert (
        duration(minutes, sign=True)
        == ("+" if minutes and minutes > 0 else "") + expected
    )
