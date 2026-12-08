import math
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

EARTH_RADIUS_M = 6_371_000


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance using the haversine formula."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def inside_schedule(now_utc: datetime, weekdays: list[int], start: str | None, end: str | None, timezone_name: str) -> bool:
    local = now_utc.astimezone(ZoneInfo(timezone_name))
    if not start and not end:
        return local.weekday() in weekdays
    if not start or not end:
        return False
    start_t = time.fromisoformat(start)
    end_t = time.fromisoformat(end)
    current_t = local.timetz().replace(tzinfo=None)
    if end_t >= start_t:
        return local.weekday() in weekdays and start_t <= current_t <= end_t
    # Overnight shift: after midnight, the weekday belongs to the previous day's shift.
    if current_t >= start_t:
        return local.weekday() in weekdays
    previous_weekday = (local.weekday() - 1) % 7
    return current_t <= end_t and previous_weekday in weekdays
