"""The extractor's prompt + output contract. Imported by BOTH the SFT dataset builder and the
runtime LLM client, so training and serving can never disagree on the format."""

from __future__ import annotations

import json

from resolver.schemas import Extraction
from resolver.taxonomy import PORTS, Reason

ALLOWED_REASONS = [r.value for r in Reason if r is not Reason.UNKNOWN]

SYSTEM_PROMPT = (
    "You extract structured fields from logistics notices. Reply with one JSON object only, keys:\n"
    f'"reason_code": one of {ALLOWED_REASONS} or "UNKNOWN" if unsure,\n'
    '"port": UN/LOCODE of the port where the event happens (e.g. "NLRTM") or null,\n'
    '"est_delay_hours": the delay the notice states, converted to hours (number) or null,\n'
    '"hold_code": customs hold code exactly as written (e.g. "H2") or null.\n'
    f"Port codes: {json.dumps(PORTS, separators=(',', ':'))}"
)

# JSON schema handed to llama.cpp (`response_format`) so decoding is grammar-constrained.
JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "reason_code": {"type": "string", "enum": [*ALLOWED_REASONS, "UNKNOWN"]},
        "port": {"type": ["string", "null"]},
        "est_delay_hours": {"type": ["number", "null"]},
        "hold_code": {"type": ["string", "null"]},
    },
    "required": ["reason_code", "port", "est_delay_hours", "hold_code"],
    "additionalProperties": False,
}


def build_messages(text: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": text},
    ]


def target_json(e: Extraction) -> str:
    """Canonical assistant answer used as the SFT label."""
    return json.dumps(
        {
            "reason_code": e.reason_code.value,
            "port": e.port,
            "est_delay_hours": e.est_delay_hours,
            "hold_code": e.hold_code,
        },
        separators=(", ", ": "),
    )
