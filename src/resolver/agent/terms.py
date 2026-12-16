"""Commercial terms used by the route optimizer. Each value cites the knowledge-base doc that states
it (tests assert the numbers appear in those docs, so the math and the citations can't drift)."""

from __future__ import annotations

from resolver.taxonomy import Reason

PENALTY_PER_HOUR = {"standard": 25.0, "express": 90.0, "critical": 300.0}  # CUST-SLA-2026
PENALTY_CAP_FRACTION = 0.20  # CUST-SLA-2026
APPROVAL_COST_USD = 5_000.0  # CUST-SLA-2026

REHANDLING_FLAT_USD = 1_500.0  # OPS-REROUTE-2026
REHANDLING_PER_KG = 0.04  # OPS-REROUTE-2026
TRANSFER_HOURS = 24.0  # OPS-REROUTE-2026
AIR_FULL_MAX_KG = 3_000.0  # OPS-REROUTE-2026
AIR_SPLIT_FRACTION = 0.25  # OPS-REROUTE-2026
AIR_HANDLING_USD = 800.0  # OPS-REROUTE-2026
INLAND_HOURS_DEFAULT = 36.0

ALTERNATE_PORTS = {  # OPS-REROUTE-2026
    "NLRTM": ("DEHAM", "GBFXT"),
    "USLAX": ("USLGB",),
    "USLGB": ("USLAX",),
}

DEMURRAGE_PER_KG_DAY = 0.01  # OPS-DEM-2026
DEMURRAGE_FREE_DAYS = 2.0  # OPS-DEM-2026

BROKER_FEE_USD = 450.0  # CUS-HOLD-2025
EXPEDITE_REDUCTION = {"H1": 0.5, "H2": 0.25, "H3": 0.5}  # CUS-HOLD-2025; CH7 not expeditable

# planning defaults when the notice gives no estimate (or the estimate is known-optimistic)
DEFAULT_DELAY_HOURS = {
    Reason.WEATHER: 30, Reason.PORT_CONGESTION: 40, Reason.CUSTOMS_HOLD: 48,
    Reason.EQUIPMENT_SHORTAGE: 28, Reason.MECHANICAL: 20, Reason.DOCUMENTATION: 18,
    Reason.ROLLOVER: 120, Reason.LABOR_STRIKE: 120, Reason.UNKNOWN: 48, Reason.NONE: 0,
}
STRIKE_ESTIMATE_MULTIPLIER = 2.0  # OPS-LABOR-2026: carrier strike estimates optimistic by >= 2x
