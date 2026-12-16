"""Discrete-day logistics simulator.

Produces three tables per run:
  shipments  - what the planner knew at departure
  notices    - one unstructured update per shipment, with ground-truth extraction columns (gt_*)
  outcomes   - actual arrival + SLA breach label, only *available* at `label_available_at`

The label delay is deliberate: in production you learn whether a shipment breached days after you
had to act on it. M6/M7 drift monitoring has to respect that (no peeking at immature labels).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from resolver.sim import templates as T
from resolver.sim.world import shortest_path
from resolver.taxonomy import (
    CARRIERS,
    DRIFT_ONLY_HOLD_CODES,
    HOLD_CODES,
    PORTS,
    PRIORITIES,
    Mode,
    Reason,
)

SLACK = {"standard": 1.30, "express": 1.15, "critical": 1.08}
STRIKE_NEIGHBOURS = {
    "NLRTM": ("DEHAM", "GBFXT"),
    "SGSIN": ("CNSHA", "INNSA"),
    "USLAX": ("USLGB",),
    "DEHAM": ("NLRTM",),
}

BASELINE_REASON_WEIGHTS = {
    Reason.WEATHER: 0.20,
    Reason.PORT_CONGESTION: 0.22,
    Reason.CUSTOMS_HOLD: 0.18,
    Reason.EQUIPMENT_SHORTAGE: 0.10,
    Reason.MECHANICAL: 0.10,
    Reason.DOCUMENTATION: 0.10,
    Reason.ROLLOVER: 0.10,
}
# (mean hours, gamma shape)
TRUE_DELAY = {
    Reason.WEATHER: (30, 2.0),
    Reason.PORT_CONGESTION: (40, 2.0),
    Reason.EQUIPMENT_SHORTAGE: (28, 2.0),
    Reason.MECHANICAL: (20, 2.0),
    Reason.DOCUMENTATION: (18, 2.0),
    Reason.LABOR_STRIKE: (170, 3.0),
}
HOLD_DELAY = {"H1": 24, "H2": 60, "H3": 36, "CH7": 120}
ROLLOVER_DELAY = {Mode.OCEAN: 168, Mode.AIR: 24, Mode.ROAD: 24}


@dataclass
class Scenario:
    """A drift injection. `ramp_days` linearly scales intensity from 0 to 1 after `start_day`."""

    kind: str  # port_strike | new_customs_code | carrier_format_change
    start_day: int
    ramp_days: int = 3
    params: dict = field(default_factory=dict)

    def intensity(self, day: int) -> float:
        if day < self.start_day:
            return 0.0
        return min(1.0, (day - self.start_day + 1) / max(1, self.ramp_days))


def parse_scenarios(spec: str, start_day: int) -> list[Scenario]:
    """'port_strike:NLRTM,new_customs_code' -> [Scenario,...]"""
    out: list[Scenario] = []
    for part in filter(None, (p.strip() for p in spec.split(","))):
        if part == "none":
            continue
        kind, _, arg = part.partition(":")
        params: dict = {}
        if kind == "port_strike":
            params["port"] = arg or "NLRTM"
        elif kind == "carrier_format_change":
            params["carrier"] = arg or "BlueStar Freight"
        elif kind != "new_customs_code":
            raise ValueError(f"unknown scenario: {kind}")
        out.append(Scenario(kind, start_day, params=params))
    return out


def _fmt_delay(rng: np.random.Generator, hours: float) -> tuple[str, float]:
    """Render a delay the way humans write it; return (text, hours implied by the text)."""
    if hours >= 48 and rng.random() < 0.5:
        days = round(hours / 24 * 2) / 2  # nearest half day
        days = max(days, 0.5)
        word = "day" if days == 1 else "days"
        prefix = rng.choice(["", "~", "about "])
        return f"{prefix}{days:g} {word}", days * 24
    h = max(1, int(round(hours)))
    unit = rng.choice(["hours", "hrs", "h"])
    sep = "" if unit == "h" else " "
    return f"{h}{sep}{unit}", float(h)


class Simulator:
    def __init__(
        self,
        seed: int = 7,
        start: datetime = datetime(2026, 9, 1),
        shipments_per_day: int = 150,
        scenarios: list[Scenario] | None = None,
    ):
        self.rng = np.random.default_rng(seed)
        self.seed = seed
        self.start = start
        self.n = shipments_per_day
        self.scenarios = scenarios or []
        self._carriers = list(CARRIERS)
        self._ports = list(PORTS)

    # -- helpers ---------------------------------------------------------------------------
    def _scn(self, kind: str) -> Scenario | None:
        return next((s for s in self.scenarios if s.kind == kind), None)

    def _gamma(self, mean: float, shape: float) -> float:
        return float(self.rng.gamma(shape, mean / shape))

    def _plan(self, mode: Mode):
        for _ in range(50):
            o, d = self.rng.choice(self._ports, 2, replace=False)
            p = shortest_path(str(o), str(d), mode)
            if p is not None and p.hours >= 4:
                return p
        return None

    # -- one shipment ------------------------------------------------------------------------
    def _shipment(self, day: int, i: int):
        rng = self.rng
        carrier = str(rng.choice(self._carriers))
        mode = CARRIERS[carrier]
        path = self._plan(mode)
        if path is None:
            return None
        priority = str(rng.choice(PRIORITIES, p=[0.65, 0.25, 0.10]))
        weight = float(
            {Mode.OCEAN: rng.lognormal(8.8, 0.6), Mode.AIR: rng.lognormal(5.8, 0.7),
             Mode.ROAD: rng.lognormal(8.3, 0.5)}[mode]
        )
        density = float(rng.lognormal(3.2 if mode is not Mode.AIR else 4.8, 0.6))  # USD/kg
        departed = self.start + timedelta(days=day, hours=float(rng.uniform(0, 24)))
        sid = f"S{self.seed % 100:02d}{day:03d}{i:04d}"
        planned = path.hours
        sla = planned * SLACK[priority]
        ship = dict(
            shipment_id=sid, carrier=carrier, mode=mode.value, origin=path.nodes[0],
            destination=path.nodes[-1], via=path.via, priority=priority,
            cargo_value_usd=round(weight * density, 2), weight_kg=round(weight, 1),
            departed_at=departed, planned_transit_hours=round(planned, 1), sla_hours=round(sla, 1),
        )

        # -- disruption process ---------------------------------------------------------
        strike = self._scn("port_strike")
        customs = self._scn("new_customs_code")
        fmt = self._scn("carrier_format_change")
        s_int = strike.intensity(day) if strike else 0.0
        strike_port = strike.params["port"] if strike else None
        reason, port, hold = Reason.NONE, path.nodes[0], None

        if strike and s_int > 0 and mode is not Mode.AIR and strike_port in path.nodes \
                and rng.random() < 0.85 * s_int:
            reason, port = Reason.LABOR_STRIKE, strike_port
        else:
            p_disrupt = 0.35
            neighbours = STRIKE_NEIGHBOURS.get(strike_port or "", ())
            spill = s_int > 0 and any(n in path.nodes for n in neighbours)
            if spill:
                p_disrupt = 0.55
            if rng.random() < p_disrupt:
                reasons, w = zip(*BASELINE_REASON_WEIGHTS.items(), strict=True)
                w = np.array(w)
                if spill:  # strike traffic diverted to neighbours -> congestion there
                    w = w + np.array([r is Reason.PORT_CONGESTION for r in reasons]) * 0.6
                reason = reasons[int(rng.choice(len(reasons), p=w / w.sum()))]
                if spill and reason is Reason.PORT_CONGESTION:
                    port = str(rng.choice([n for n in neighbours if n in path.nodes]))
                elif reason is Reason.CUSTOMS_HOLD:
                    port = path.nodes[-1]
                else:
                    port = str(rng.choice(path.nodes[:-1] if len(path.nodes) > 1 else path.nodes))

        # true delay + what the notice *claims*
        est_factor = float(rng.lognormal(0.0, 0.45))
        if reason is Reason.NONE:
            true_delay = 0.0
        elif reason is Reason.CUSTOMS_HOLD:
            c_int = customs.intensity(day) if customs else 0.0
            if rng.random() < 0.6 * c_int:
                hold = "CH7"
                est_factor = float(rng.uniform(0.4, 0.6))  # brokers underestimate the new review
            else:
                hold = str(rng.choice(list(HOLD_CODES), p=[0.4, 0.3, 0.3]))
            true_delay = self._gamma(HOLD_DELAY[hold], 2.5)
        elif reason is Reason.ROLLOVER:
            true_delay = self._gamma(ROLLOVER_DELAY[mode], 4.0)
        else:
            mean, shape = TRUE_DELAY[reason]
            if reason is Reason.MECHANICAL and mode is Mode.AIR:
                mean = 10
            true_delay = self._gamma(mean, shape)
            if reason is Reason.LABOR_STRIKE:
                est_factor = float(rng.uniform(0.3, 0.5))  # carriers are optimistic in strikes

        # things that happen *after* the notice and that it cannot know about
        later = self._gamma(30, 1.5) if rng.random() < 0.18 else 0.0
        noise = float(rng.normal(0, 0.05 * planned))
        actual = planned + max(-0.08 * planned, noise) + true_delay + later
        hours_since = float(rng.uniform(0.05, 0.6)) * planned

        # -- notice text ------------------------------------------------------------------
        delay_txt, est_hours = ("", None)
        if reason is not Reason.NONE:
            delay_txt, est_hours = _fmt_delay(rng, max(1.0, true_delay * est_factor))
        terse = fmt is not None and carrier == fmt.params["carrier"] \
            and rng.random() < fmt.intensity(day)
        if terse:
            tpl = str(rng.choice(T.TERSE))
            if est_hours is not None:
                est_hours = float(max(1, int(round(est_hours))))
        elif reason is Reason.LABOR_STRIKE:
            tpl = str(rng.choice(T.STRIKE))
        elif hold == "CH7":
            tpl = str(rng.choice(T.NEW_CUSTOMS))
        elif rng.random() < 0.15:
            tpl = str(rng.choice(T.LONG_TAIL[reason]))
        else:
            tpl = str(rng.choice(T.BASELINE[reason]))
        text = tpl.format(
            carrier=carrier, sid=sid, port=port, port_name=PORTS[port], delay=delay_txt,
            delay_h=int(round(est_hours)) if est_hours else 0, hold=hold or "",
            hold_desc=(HOLD_CODES | DRIFT_ONLY_HOLD_CODES).get(hold or "", ""),
            code=T.TERSE_REASON[reason],
        )
        text += str(rng.choice(T.FOOTERS)).format(ticket=int(rng.integers(10_000, 99_999)))
        if rng.random() < 0.08:
            text = self._typo(text)
        if rng.random() < 0.05:
            text = text.upper()

        source = {
            Reason.NONE: str(rng.choice(["edi_status", "iot"])),
            Reason.CUSTOMS_HOLD: "customs",
            Reason.WEATHER: str(rng.choice(["weather_feed", "carrier_email"])),
        }.get(reason, "edi_status" if terse else "carrier_email")

        notice = dict(
            notice_id=f"N{sid[1:]}", shipment_id=sid,
            received_at=departed + timedelta(hours=hours_since), source=source, text=text,
            hours_since_departure=round(hours_since, 1),
            gt_reason_code=reason.value, gt_port=port if reason is not Reason.NONE else None,
            gt_est_delay_hours=None if est_hours is None else round(est_hours, 1),
            gt_hold_code=hold, drift_tag=self._tag(reason, hold, terse),
        )
        outcome = dict(
            shipment_id=sid, actual_transit_hours=round(actual, 1),
            breached=bool(actual > sla), true_reason=reason.value,
            true_delay_hours=round(true_delay, 1),
            label_available_at=departed + timedelta(hours=actual),
        )
        return ship, notice, outcome

    def _typo(self, text: str) -> str:
        """Swap two adjacent letters in one ordinary word (never IDs, codes or numbers)."""
        words = text.split(" ")
        idx = [i for i, w in enumerate(words) if w.isalpha() and w.islower() and len(w) > 5]
        if not idx:
            return text
        i = int(self.rng.choice(idx))
        w = words[i]
        j = int(self.rng.integers(1, len(w) - 2))
        words[i] = w[:j] + w[j + 1] + w[j] + w[j + 2 :]
        return " ".join(words)

    @staticmethod
    def _tag(reason: Reason, hold: str | None, terse: bool) -> str:
        if terse:
            return "carrier_format_change"
        if reason is Reason.LABOR_STRIKE:
            return "port_strike"
        if hold == "CH7":
            return "new_customs_code"
        return "baseline"

    def run(self, days: int, start_day: int = 0) -> dict[str, pd.DataFrame]:
        rows: dict[str, list] = {"shipments": [], "notices": [], "outcomes": []}
        for day in range(start_day, start_day + days):
            n = max(1, int(self.rng.poisson(self.n)))
            for i in range(n):
                r = self._shipment(day, i)
                if r is None:
                    continue
                for k, v in zip(rows, r, strict=True):
                    rows[k].append(v)
        return {k: pd.DataFrame(v) for k, v in rows.items()}


def describe(tables: dict[str, pd.DataFrame]) -> dict:
    n, o = tables["notices"], tables["outcomes"]
    return {
        "shipments": len(tables["shipments"]),
        "breach_rate": round(float(o["breached"].mean()), 3) if len(o) else math.nan,
        "reasons": n["gt_reason_code"].value_counts().to_dict(),
        "drift_tags": n["drift_tag"].value_counts().to_dict(),
    }
