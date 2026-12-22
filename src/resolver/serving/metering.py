"""Per-team LLM token budgets, enforced where the tokens are spent (M5, ADR-007).

The gateway (local `resolver-gateway`, or APIM in Azure) authenticates the caller and stamps
`x-team` + `x-team-token-budget`; the API proves those headers came from the gateway with a shared
secret. Why the budget lives here and not in the gateway: the SLM calls are API -> llama, inside
the environment, so the gateway never sees them; and APIM Consumption (the $0 tier) has no
`llm-token-limit` policy anyway. Semantics follow APIM's token quota: checked before the call,
charged with actual usage after it, 403 once exhausted, remaining shown in a response header.

State is in-process: correct with one replica (Container Apps max_replicas = 1 in this project).
More replicas need a shared counter (Redis / blob with ETags) - noted in ADR-007.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime


class TokenMeter:
    def __init__(self, clock: Callable[[], datetime] | None = None):
        self._used: dict[tuple[str, str], int] = defaultdict(int)
        self._lock = threading.Lock()
        self._clock = clock or (lambda: datetime.now(UTC))

    def _day(self) -> str:
        return self._clock().strftime("%Y-%m-%d")

    def used(self, team: str) -> int:
        with self._lock:
            return self._used[(team, self._day())]

    def charge(self, team: str, tokens: int) -> int:
        with self._lock:
            key = (team, self._day())
            self._used[key] += max(0, int(tokens))
            return self._used[key]

    def remaining(self, team: str, budget: int) -> int:
        return max(0, budget - self.used(team))
