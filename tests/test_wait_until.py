from datetime import datetime, timedelta, timezone

import pytest

from automation.wait_until import MAX_WAIT_SECONDS, parse_timestamp, wait_until


class Clock:
    def __init__(self):
        self.value = datetime(2026, 9, 14, 3, 59, tzinfo=timezone.utc)
        self.elapsed = 0
        self.sleeps = []

    def now(self):
        return self.value

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.elapsed += seconds
        self.value += timedelta(seconds=seconds)

    def wait(self, value, **overrides):
        arguments = dict(now=self.now, sleep=self.sleep,
                         monotonic=self.monotonic, emit=lambda _: None)
        arguments.update(overrides)
        return wait_until(value, **arguments)


@pytest.mark.parametrize("value", ["", "Monday", "2026-09-14", "2026-09-14T04:00:00", "2026-13-14T04:00:00Z"])
def test_rejects_missing_invalid_and_timezone_free_timestamps(value):
    with pytest.raises(ValueError):
        parse_timestamp(value)


def test_accepts_explicit_offset_and_normalizes_to_utc():
    assert parse_timestamp("2026-09-14T00:00:00-04:00") == datetime(2026, 9, 14, 4, tzinfo=timezone.utc)


def test_past_target_opens_immediately():
    clock = Clock()
    clock.wait("2026-09-14T03:00:00Z")
    assert clock.sleeps == []


def test_future_target_opens_at_target_with_bounded_sleeps():
    clock = Clock()
    target = clock.wait("2026-09-14T04:00:00Z")
    assert clock.now() == target
    assert clock.sleeps == [30, 30]


def test_excessive_wait_rejected_before_sleeping():
    clock = Clock()
    target = clock.now() + timedelta(seconds=MAX_WAIT_SECONDS + 1)
    with pytest.raises(ValueError, match="five hours"):
        clock.wait(target.isoformat())
    assert clock.sleeps == []


def test_clock_adjustment_cannot_wait_beyond_hard_limit():
    clock = Clock()

    def frozen_wall_clock(seconds):
        clock.elapsed += seconds
        clock.sleeps.append(seconds)

    with pytest.raises(RuntimeError, match="waiting limit"):
        clock.wait("2026-09-14T04:00:00Z", sleep=frozen_wall_clock)
    assert clock.elapsed == MAX_WAIT_SECONDS
    assert max(clock.sleeps) <= 30
