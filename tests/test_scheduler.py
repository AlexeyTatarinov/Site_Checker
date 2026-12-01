from datetime import datetime
from zoneinfo import ZoneInfo

from site_checker.config import Schedule
from site_checker.scheduler import next_run_time

S = Schedule(timezone="Europe/Moscow", times=["09:00", "15:00", "21:00"])
MSK = ZoneInfo("Europe/Moscow")


def test_next_same_day():
    assert next_run_time(datetime(2026, 12, 1, 10, 0, tzinfo=MSK), S) == datetime(2026, 12, 1, 15, 0, tzinfo=MSK)


def test_next_rolls_to_tomorrow():
    assert next_run_time(datetime(2026, 12, 1, 21, 0, tzinfo=MSK), S) == datetime(2026, 12, 2, 9, 0, tzinfo=MSK)


def test_other_timezone_input():
    now = datetime(2026, 12, 1, 5, 30, tzinfo=ZoneInfo("UTC"))  # 08:30 МСК
    assert next_run_time(now, S) == datetime(2026, 12, 1, 9, 0, tzinfo=MSK)
