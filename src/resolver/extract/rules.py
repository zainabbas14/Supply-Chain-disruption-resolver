"""Baseline rule extractor.

Two jobs: (1) a zero-cost fallback when the SLM is down or returns garbage; (2) the baseline the
fine-tuned SLM must beat in the eval gate. It deliberately knows only baseline vocabulary - which
is exactly why its UNKNOWN rate is a cheap, label-free drift signal.
"""

from __future__ import annotations

import re
import time

from resolver.schemas import Extraction, ExtractionResult
from resolver.taxonomy import HOLD_CODES, PORTS, Reason

VERSION = "rules-1.0"

# ordered: first strong match wins; customs before docs ("customs ... documentation incomplete")
PATTERNS: list[tuple[Reason, re.Pattern]] = [
    (Reason.CUSTOMS_HOLD, re.compile(r"\bcustoms\b", re.I)),
    (Reason.ROLLOVER, re.compile(r"\brolled\b|\brollover\b|\bbumped\b|\bnot loaded\b", re.I)),
    (Reason.WEATHER, re.compile(r"weather|typhoon|storm|sea conditions", re.I)),
    (Reason.PORT_CONGESTION, re.compile(r"congestion|berth|anchorage|vessel queue", re.I)),
    (Reason.EQUIPMENT_SHORTAGE, re.compile(r"shortage|no empty|reefer units", re.I)),
    (Reason.MECHANICAL, re.compile(r"mechanical|engine|technical delay|repairs", re.I)),
    (Reason.DOCUMENTATION, re.compile(r"invoice|bill of lading|documentation", re.I)),
    (Reason.NONE, re.compile(r"on schedule|as planned|per plan|no exceptions", re.I)),
]

_NAME_TO_CODE = {name.lower(): code for code, name in PORTS.items()}
_PORT_CODE = re.compile(r"\b(" + "|".join(PORTS) + r")\b", re.I)
_PORT_NAME = re.compile(r"\b(" + "|".join(re.escape(n) for n in _NAME_TO_CODE) + r")\b", re.I)
_HOLD = re.compile(r"\b(" + "|".join(HOLD_CODES) + r")\b")
_DAYS = re.compile(r"(\d+(?:\.\d+)?)\s*days?\b", re.I)
_HOURS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:hours|hrs|h)\b", re.I)


def _port(text: str) -> str | None:
    if m := _PORT_CODE.search(text):
        return m.group(1).upper()
    if m := _PORT_NAME.search(text):
        return _NAME_TO_CODE[m.group(1).lower()]
    return None


def _delay(text: str) -> float | None:
    if m := _DAYS.search(text):
        return round(float(m.group(1)) * 24, 1)
    if m := _HOURS.search(text):
        return float(m.group(1))
    return None


class RuleExtractor:
    backend = "rules"
    model_version = VERSION

    def extract(self, text: str) -> ExtractionResult:
        t0 = time.perf_counter()
        hits = [r for r, pat in PATTERNS if pat.search(text)]
        if not hits:
            reason, conf = Reason.UNKNOWN, 0.1
        else:
            reason = hits[0]
            conf = 0.9 if len(hits) == 1 else 0.6
        e = Extraction(
            reason_code=reason,
            port=None if reason in (Reason.NONE, Reason.UNKNOWN) else _port(text),
            est_delay_hours=None if reason is Reason.NONE else _delay(text),
            hold_code=(m.group(1) if (m := _HOLD.search(text)) else None)
            if reason is Reason.CUSTOMS_HOLD else None,
            confidence=conf,
        )
        return ExtractionResult(
            extraction=e, backend=self.backend, model_version=self.model_version,
            latency_ms=(time.perf_counter() - t0) * 1000,
        )
