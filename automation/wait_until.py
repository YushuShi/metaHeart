"""Release a one-time workflow gate at an explicit timestamp, without API calls."""
from __future__ import annotations

from datetime import datetime, timezone
import os
import time

MAX_WAIT_SECONDS = 5 * 60 * 60
POLL_SECONDS = 30


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("NOT_BEFORE must be an ISO 8601 timestamp with a timezone.")
    try:
        target = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("NOT_BEFORE must be an ISO 8601 timestamp with a timezone.") from None
    if target.tzinfo is None or target.utcoffset() is None:
        raise ValueError("NOT_BEFORE must include Z or an explicit UTC offset.")
    return target.astimezone(timezone.utc)


def wait_until(value: str, *, now=utc_now, sleep=time.sleep,
               monotonic=time.monotonic, emit=print) -> datetime:
    target = parse_timestamp(value)
    remaining = (target - now()).total_seconds()
    if remaining > MAX_WAIT_SECONDS:
        raise ValueError("NOT_BEFORE may be at most five hours in the future.")
    deadline = monotonic() + MAX_WAIT_SECONDS
    emit(f"One-time start gate: {target.isoformat()}; no model calls occur while waiting.")
    next_progress = monotonic()
    while remaining > 0:
        current_tick = monotonic()
        available = deadline - current_tick
        if available <= 0:
            raise RuntimeError("The five-hour waiting limit was reached before the target timestamp.")
        if current_tick >= next_progress:
            emit(f"Waiting: {remaining:.0f} seconds until the start gate opens.")
            next_progress = current_tick + 300
        sleep(min(POLL_SECONDS, remaining, available))
        remaining = (target - now()).total_seconds()
    emit(f"Start gate open at {now().astimezone(timezone.utc).isoformat()}.")
    return target


if __name__ == "__main__":
    try:
        wait_until(os.environ.get("NOT_BEFORE", ""))
    except (ValueError, RuntimeError) as error:
        print(f"Scheduled start rejected: {error}", flush=True)
        raise SystemExit(1)
