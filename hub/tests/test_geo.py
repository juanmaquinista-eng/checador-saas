from datetime import datetime, timezone
from app.geo import distance_m, inside_schedule


def test_same_coordinate_is_zero_distance():
    assert distance_m(28.6353, -106.0889, 28.6353, -106.0889) == 0


def test_distance_between_nearby_points_is_reasonable():
    distance = distance_m(28.6353, -106.0889, 28.6362, -106.0889)
    assert 90 < distance < 110


def test_schedule_weekday_in_chihuahua_timezone():
    # 2026-11-11 09:00 in Chihuahua (UTC-7) = 16:00 UTC.
    now = datetime(2026, 11, 11, 16, 0, tzinfo=timezone.utc)
    assert inside_schedule(now, [2], "08:00", "18:00", "America/Chihuahua")
    assert not inside_schedule(now, [1], "08:00", "18:00", "America/Chihuahua")


def test_overnight_schedule_uses_previous_weekday_after_midnight():
    # Wednesday 02:00 in Chihuahua is within Tuesday's 22:00–06:00 shift.
    now = datetime(2026, 11, 11, 9, 0, tzinfo=timezone.utc)
    assert inside_schedule(now, [1], "22:00", "06:00", "America/Chihuahua")
