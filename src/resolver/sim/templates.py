"""Notice text templates.

BASELINE templates are what the production extractor is trained on. DRIFT templates use vocabulary
and formats that never appear in baseline data: a new disruption type (strike), a new customs code
(CH7), and a carrier that switches to terse EDI-style codes. Placeholders:
{carrier} {sid} {port} {port_name} {delay} {hold} {hold_desc}
"""

from __future__ import annotations

from resolver.taxonomy import Reason

BASELINE: dict[Reason, list[str]] = {
    Reason.NONE: [
        "{carrier}: shipment {sid} on schedule. Departed {port_name} ({port}) as planned.",
        "Status update for {sid}: in transit, no exceptions reported at {port}.",
        "{sid} - vessel sailing per plan from {port_name}. ETA unchanged.",
    ],
    Reason.WEATHER: [
        "{carrier} advisory: {sid} delayed approx {delay} due to severe weather near {port_name} ({port}).",
        "Typhoon warning at {port}. Shipment {sid} expected to be held about {delay}.",
        "Heavy storm conditions at {port_name} - departure of {sid} postponed by {delay}.",
        "Weather delay: {sid} waiting at {port} for sea conditions to improve, est. {delay}.",
    ],
    Reason.PORT_CONGESTION: [
        "Port congestion at {port_name} ({port}): berthing for {sid} delayed by {delay}.",
        "{carrier}: yard congestion at {port}, {sid} expected to wait {delay} for a berth window.",
        "Vessel queue at {port_name}. {sid} anchorage wait estimated {delay}.",
    ],
    Reason.CUSTOMS_HOLD: [
        "Customs hold {hold} ({hold_desc}) placed on {sid} at {port_name} ({port}). Expected release in {delay}.",
        "{sid}: customs status {hold} at {port}. Clearance delayed approx {delay}.",
        "Customs notice - shipment {sid} held under code {hold} at {port_name}; release est. {delay}.",
    ],
    Reason.EQUIPMENT_SHORTAGE: [
        "{carrier}: container equipment shortage at {port_name}; {sid} loading pushed {delay}.",
        "No empty reefer units available at {port}. {sid} delayed about {delay}.",
        "Chassis shortage at {port_name} ({port}) affecting {sid}, delay of {delay} expected.",
    ],
    Reason.MECHANICAL: [
        "Mechanical issue on vessel carrying {sid} near {port_name}. Repairs need roughly {delay}.",
        "{carrier}: engine fault reported, {sid} delayed {delay} at {port}.",
        "Aircraft technical delay at {port}; {sid} rebooked with {delay} delay.",
    ],
    Reason.DOCUMENTATION: [
        "Missing commercial invoice for {sid} at {port_name}. Documentation issue may add {delay}.",
        "{sid}: bill of lading discrepancy at {port}, correction required, approx {delay} delay.",
        "Documentation error on {sid} at {port_name} ({port}); expected impact {delay}.",
    ],
    Reason.ROLLOVER: [
        "{carrier}: {sid} rolled over to next sailing from {port_name} due to overbooking. New ETA +{delay}.",
        "Cargo rollover - {sid} not loaded at {port}, moved to next departure ({delay} later).",
        "{sid} bumped from scheduled departure at {port_name}; rolled to later service, +{delay}.",
    ],
}

# Long-tail phrasing that is still *baseline* (present in training data) but that a keyword
# rulebook misses. This is what makes the fine-tuned SLM worth its latency over regexes.
LONG_TAIL: dict[Reason, list[str]] = {
    Reason.NONE: [
        "{sid}: milestone reached at {port_name}, tracking nominal.",
        "Heads-up all good on {sid}, left {port} on time.",
    ],
    Reason.WEATHER: [
        "Gale-force winds - pilots suspended at {port_name}. {sid} sits tight approx {delay}.",
        "Dense fog closed the channel at {port}; {sid} slips {delay}.",
        "Cyclone track forces vessel with {sid} to divert around {port_name}, adds {delay}.",
    ],
    Reason.PORT_CONGESTION: [
        "Terminal at {port_name} running over capacity, {sid} waiting for a slot ~{delay}.",
        "Backlog of ships outside {port}. {sid} won't work cargo for {delay}.",
    ],
    Reason.CUSTOMS_HOLD: [
        "Border agency stopped {sid} at {port_name} under {hold} ({hold_desc}); release approx {delay}.",
        "{sid} flagged {hold} by import authorities at {port}, cleared in about {delay}.",
    ],
    Reason.EQUIPMENT_SHORTAGE: [
        "Box availability tight at {port_name}. {sid} can't be stuffed for {delay}.",
        "Not enough 40ft units at {port} - {sid} slips {delay}.",
    ],
    Reason.MECHANICAL: [
        "Aircraft AOG at {port_name}, {sid} moves on the next rotation, +{delay}.",
        "Propulsion fault on the ship with {sid} off {port}; tow and fix approx {delay}.",
    ],
    Reason.DOCUMENTATION: [
        "Packing list missing for {sid} at {port_name}, paperwork fix approx {delay}.",
        "{sid}: certificate of origin rejected at {port}, re-issue needs {delay}.",
    ],
    Reason.ROLLOVER: [
        "{sid} shut out of the {port_name} sailing, booked on next vessel (+{delay}).",
        "Space withdrawn on {port} departure; {sid} carried forward {delay}.",
    ],
}

# --- drift-only vocabulary -------------------------------------------------------------------
STRIKE: list[str] = [
    "Industrial action at {port_name} ({port}): dockworkers' walkout halts operations. {sid} affected, carrier estimates {delay}.",
    "{carrier}: union stoppage at {port}. Terminal closed until further notice; {sid} impact provisionally {delay}.",
    "Labour dispute escalates at {port_name} - gangs not reporting. {sid} on hold, est. {delay} (subject to negotiations).",
    "Walkout by stevedores at {port}. All moves suspended; {sid} likely delayed {delay}.",
]

NEW_CUSTOMS: list[str] = [
    "Customs bulletin: {sid} at {port_name} flagged {hold} - {hold_desc} under revised tariff schedule. Release est. {delay}.",
    "{sid}: entry suspended pending {hold_desc} ({hold}) at {port}. Broker estimates {delay}.",
    "New tariff rules - {sid} subject to {hold} review at {port_name} ({port}); expected {delay}.",
]

# carrier switches to terse codes; reason keyword is an abbreviation the baseline never shows
TERSE_REASON = {
    Reason.WEATHER: "WX",
    Reason.PORT_CONGESTION: "CGST",
    Reason.CUSTOMS_HOLD: "CSTM",
    Reason.EQUIPMENT_SHORTAGE: "EQP",
    Reason.MECHANICAL: "MECH",
    Reason.DOCUMENTATION: "DOCS",
    Reason.ROLLOVER: "RLV",
    Reason.NONE: "OK",
    Reason.LABOR_STRIKE: "LBR",
}
TERSE: list[str] = [
    "STS|{sid}|LOC={port}|RSN={code}|ETA+{delay_h}H",
    "{sid} EXC {code} @{port} DLY {delay_h}H",
]

FOOTERS = [
    "",
    "",
    " This is an automated message, please do not reply.",
    " -- Ops desk",
    " Ref ticket #{ticket}.",
]
