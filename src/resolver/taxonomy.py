"""Closed vocabularies for the simulated logistics world.

Carriers are fictional on purpose. Ports use real UN/LOCODEs so the lane graph is plausible.
`DRIFT_ONLY_*` entries never appear in baseline data: they exist so drift scenarios can introduce
vocabulary the production models have never seen (the whole point of the M6/M7 loop).
"""

from __future__ import annotations

from enum import StrEnum


class Mode(StrEnum):
    OCEAN = "ocean"
    AIR = "air"
    ROAD = "road"


class Reason(StrEnum):
    NONE = "NONE"  # status update, no disruption
    WEATHER = "WEATHER"
    PORT_CONGESTION = "PORT_CONGESTION"
    CUSTOMS_HOLD = "CUSTOMS_HOLD"
    EQUIPMENT_SHORTAGE = "EQUIPMENT_SHORTAGE"
    MECHANICAL = "MECHANICAL"
    DOCUMENTATION = "DOCUMENTATION"
    ROLLOVER = "ROLLOVER"  # cargo rolled to a later sailing/flight
    LABOR_STRIKE = "LABOR_STRIKE"  # drift-only in the simulator
    UNKNOWN = "UNKNOWN"  # extractor could not classify


BASELINE_REASONS: tuple[Reason, ...] = (
    Reason.NONE,
    Reason.WEATHER,
    Reason.PORT_CONGESTION,
    Reason.CUSTOMS_HOLD,
    Reason.EQUIPMENT_SHORTAGE,
    Reason.MECHANICAL,
    Reason.DOCUMENTATION,
    Reason.ROLLOVER,
)

# Customs hold codes. H1-H3 are "known"; CH7 is a new tariff-reclassification hold (drift-only).
HOLD_CODES: dict[str, str] = {
    "H1": "documentation incomplete",
    "H2": "physical inspection",
    "H3": "duties unpaid",
}
DRIFT_ONLY_HOLD_CODES: dict[str, str] = {
    "CH7": "tariff reclassification review",
}
ALL_HOLD_CODES = {**HOLD_CODES, **DRIFT_ONLY_HOLD_CODES}

PORTS: dict[str, str] = {
    "CNSHA": "Shanghai",
    "CNNGB": "Ningbo",
    "SGSIN": "Singapore",
    "AEJEA": "Jebel Ali",
    "PKKHI": "Karachi",
    "INNSA": "Nhava Sheva",
    "NLRTM": "Rotterdam",
    "DEHAM": "Hamburg",
    "GBFXT": "Felixstowe",
    "USLAX": "Los Angeles",
    "USLGB": "Long Beach",
    "USNYC": "New York",
}

CARRIERS: dict[str, Mode] = {
    "Oceanic Line": Mode.OCEAN,
    "BlueStar Freight": Mode.OCEAN,
    "TransMeridian Shipping": Mode.OCEAN,
    "Northwind Air Cargo": Mode.AIR,
    "Skybridge Cargo": Mode.AIR,
    "Roadrunner Haulage": Mode.ROAD,
}

PRIORITIES = ("standard", "express", "critical")
