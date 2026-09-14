from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import shlex
from types import SimpleNamespace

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


def workflow_job(name):
    path = Path(__file__).resolve().parents[1] / ".github/workflows/monthly-evidence-update.yml"
    match = re.search(r"^  " + name + r":\n(.*?)(?=^  [A-Za-z_]|\Z)",
                      path.read_text(), re.MULTILINE | re.DOTALL)
    assert match, f"Workflow job {name} is missing"
    return match.group(1)


def job_condition(name, event, mode, not_before, result, cancelled):
    expression = next(line.removeprefix("    if: ") for line in workflow_job(name).splitlines()
                      if line.startswith("    if: "))
    expression = expression.removeprefix("${{").removesuffix("}}").strip()
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = expression.replace("!cancelled()", "not cancelled()")
    # Evaluate the workflow's small Boolean guard using synthetic event contexts.
    context = {"github": SimpleNamespace(event_name=event),
               "inputs": SimpleNamespace(mode=mode, not_before=not_before),
               "needs": SimpleNamespace(wait_for_start=SimpleNamespace(result=result)),
               "always": lambda: True, "cancelled": lambda: cancelled}
    return eval(expression, {"__builtins__": {}}, context)


@pytest.mark.parametrize("event,mode,not_before,result,cancelled,waits,updates", [
    ("schedule", "", "", "skipped", False, False, True),
    ("workflow_dispatch", "preflight", "", "skipped", False, False, True),
    ("workflow_dispatch", "preflight", "2026-09-14T04:00:00Z", "skipped", False, False, True),
    ("workflow_dispatch", "update", "", "skipped", False, False, True),
    ("workflow_dispatch", "update", "2026-09-14T04:00:00Z", "success", False, True, False),
    ("workflow_dispatch", "update", "2026-09-14T04:00:00Z", "failure", False, True, False),
    ("workflow_dispatch", "update", "2026-09-14T04:00:00Z", "cancelled", True, True, False),
    ("workflow_dispatch", "update", "", "skipped", True, False, False),
])
def test_workflow_routes_each_event_without_duplicate_screening(event, mode, not_before,
                                                               result, cancelled, waits, updates):
    arguments = (event, mode, not_before, result, cancelled)
    assert job_condition("wait_for_start", *arguments) is waits
    assert job_condition("update", *arguments) is updates


def test_delayed_gate_queues_fresh_immediate_update_without_api_credentials():
    body = workflow_job("wait_for_start")
    assert "${{ secrets." not in body
    assert "      actions: write" in body
    assert "GH_TOKEN: ${{ github.token }}" in body
    assert "DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}" in body
    dispatch = next(line.strip().removeprefix("run: ") for line in body.splitlines()
                    if line.strip().startswith("run: gh workflow run"))
    assert shlex.split(dispatch) == [
        "gh", "workflow", "run", "monthly-evidence-update.yml",
        "--repo", "$GITHUB_REPOSITORY", "--ref", "$DEFAULT_BRANCH",
        "-f", "mode=update", "-f", "not_before=",
    ]
