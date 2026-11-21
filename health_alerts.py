"""Background-loop health monitoring with owner alerting.

The scheduled loops (world cycle, notifications, status) already catch
their own exceptions and keep running — by design, so one bad cycle can
never kill the loop. The gap that leaves is visibility: a loop can fail
every iteration forever and nobody knows unless someone reads the logs.

LoopHealthMonitor closes that gap. Loops report each iteration's outcome;
after `failure_threshold` consecutive failures the monitor asks for one
alert, then stays quiet for `alert_cooldown_seconds` no matter how long
the failure continues. A single success resets the streak.
"""

from __future__ import annotations

import time


class LoopHealthMonitor:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        alert_cooldown_seconds: float = 3600.0,
    ) -> None:
        self._failure_threshold = max(1, int(failure_threshold))
        self._alert_cooldown = max(0.0, float(alert_cooldown_seconds))
        self._failures: dict[str, int] = {}
        self._last_alert: dict[str, float] = {}

    def record(self, loop_name: str, ok: bool, *, now: float | None = None) -> bool:
        """Record one iteration outcome; return True when an alert is due."""
        if ok:
            self._failures[loop_name] = 0
            return False
        moment = time.time() if now is None else float(now)
        count = self._failures.get(loop_name, 0) + 1
        self._failures[loop_name] = count
        if count < self._failure_threshold:
            return False
        if moment - self._last_alert.get(loop_name, float("-inf")) < self._alert_cooldown:
            return False
        self._last_alert[loop_name] = moment
        return True

    def consecutive_failures(self, loop_name: str) -> int:
        return self._failures.get(loop_name, 0)
