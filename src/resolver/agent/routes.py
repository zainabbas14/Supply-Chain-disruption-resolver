"""Deterministic mitigation planner (ADR-003).

The LLM never invents routes. Options come from the lane graph in `sim.world`, costs/penalties
from `terms` (which cite the knowledge base), and ranking is plain arithmetic:
    score = added_cost + expected_SLA_penalty
so every recommendation is reproducible and auditable.
"""

from __future__ import annotations

from resolver.agent import terms as K
from resolver.schemas import Extraction, RouteOption, Shipment
from resolver.sim.world import (
    AIR_HANDLING_HOURS,
    air_hours,
    freight_cost,
    nearest_air_hub,
    shortest_path,
)
from resolver.taxonomy import Mode, Reason


def penalty(ship: Shipment, eta_hours: float) -> float:
    late = max(0.0, eta_hours - ship.sla_hours)
    return min(late * K.PENALTY_PER_HOUR[ship.priority],
               K.PENALTY_CAP_FRACTION * ship.cargo_value_usd)


def planning_delay(ext: Extraction) -> tuple[float, list[str]]:
    """Delay to plan against. Never trust a strike estimate; widen low-confidence ones."""
    notes: list[str] = []
    d = ext.est_delay_hours
    if d is None:
        d = float(K.DEFAULT_DELAY_HOURS.get(ext.reason_code, 48))
        notes.append(f"notice gave no estimate; planning default {d:.0f}h")
    if ext.reason_code is Reason.LABOR_STRIKE:
        d *= K.STRIKE_ESTIMATE_MULTIPLIER
        notes.append("strike estimate doubled per OPS-LABOR-2026")
    if ext.confidence < 0.5:
        d *= 1.5
        notes.append(f"low extraction confidence ({ext.confidence:.2f}); delay widened 1.5x")
    return d, notes


class RouteOptimizer:
    def options(self, ship: Shipment, ext: Extraction, hours_since: float) -> list[RouteOption]:
        planned = shortest_path(ship.origin, ship.destination, ship.mode)
        nodes = list(planned.nodes) if planned else [ship.origin, ship.destination]
        current = self._current_node(ship, nodes, hours_since)
        remaining = nodes[nodes.index(current):]
        remaining_hours = max(0.0, ship.planned_transit_hours - hours_since)
        delay, notes = planning_delay(ext)

        opts = [self._wait(ship, hours_since, remaining_hours, delay, notes)]
        if ship.mode is not Mode.AIR and ext.port and ext.port in remaining:
            opts += self._reroute(ship, current, ext.port, hours_since, remaining_hours)
        if ship.mode is not Mode.AIR:
            air = self._air(ship, current, hours_since, remaining_hours, delay)
            if air is not None:
                opts.append(air)
        if ext.reason_code is Reason.CUSTOMS_HOLD:
            opts.append(self._expedite(ship, ext, hours_since, remaining_hours, delay))

        feasible = sorted((o for o in opts if o.feasible), key=lambda o: o.total_score_usd)
        infeasible = [o for o in opts if not o.feasible]
        ranked = feasible + infeasible
        for i, o in enumerate(ranked, 1):
            o.option_id = f"opt-{i}"
        return ranked

    # -- helpers -------------------------------------------------------------------------
    @staticmethod
    def _current_node(ship: Shipment, nodes: list[str], hours_since: float) -> str:
        acc, current = 0.0, nodes[0]
        for a, b in zip(nodes[:-1], nodes[1:], strict=True):
            leg = shortest_path(a, b, ship.mode)
            acc += leg.hours if leg else 0.0
            if acc <= hours_since and b != nodes[-1]:
                current = b
        return current

    @staticmethod
    def _opt(kind, desc, path, eta, cost, ship, notes=None, feasible=True, pen=None) -> RouteOption:
        p = penalty(ship, eta) if pen is None else pen
        return RouteOption(
            option_id="", kind=kind, description=desc, path=path, eta_hours=round(eta, 1),
            added_cost_usd=round(cost, 2), expected_penalty_usd=round(p, 2),
            total_score_usd=round(cost + p, 2), feasible=feasible, notes=notes or [],
        )

    def _wait(self, ship, hours_since, remaining_hours, delay, notes) -> RouteOption:
        eta = hours_since + remaining_hours + delay
        billable_days = max(0.0, delay / 24 - K.DEMURRAGE_FREE_DAYS)
        cost = ship.weight_kg * K.DEMURRAGE_PER_KG_DAY * billable_days
        return self._opt("wait", f"Hold on current routing and absorb ~{delay:.0f}h delay",
                         [ship.origin, ship.destination], eta, cost, ship, list(notes))

    def _reroute(self, ship, current, bad, hours_since, remaining_hours) -> list[RouteOption]:
        out: list[RouteOption] = []
        old_cost = freight_cost(remaining_hours, ship.weight_kg, ship.mode)
        rehandle = K.REHANDLING_FLAT_USD + K.REHANDLING_PER_KG * ship.weight_kg
        if bad == ship.destination:
            for alt in K.ALTERNATE_PORTS.get(bad, ()):
                start = current if current != bad else ship.origin
                p = shortest_path(start, alt, ship.mode, avoid=frozenset({bad}))
                if p is None:
                    continue
                inland = shortest_path(alt, bad, Mode.ROAD)
                inland_h = inland.hours if inland else K.INLAND_HOURS_DEFAULT
                inland_cost = freight_cost(inland_h, ship.weight_kg, Mode.ROAD)
                eta = hours_since + p.hours + K.TRANSFER_HOURS + inland_h
                cost = max(0.0, freight_cost(p.hours, ship.weight_kg, ship.mode) - old_cost) \
                    + rehandle + inland_cost
                out.append(self._opt(
                    "reroute_port", f"Divert discharge to {alt}, truck to {bad}",
                    [*p.nodes, bad], eta, cost, ship, ["destination change: approval required"]))
        else:
            if current == bad:
                return out
            p = shortest_path(current, ship.destination, ship.mode, avoid=frozenset({bad}))
            if p is not None:
                eta = hours_since + p.hours + K.TRANSFER_HOURS
                cost = max(0.0, freight_cost(p.hours, ship.weight_kg, ship.mode) - old_cost) \
                    + rehandle
                out.append(self._opt("reroute_port", f"Route around {bad} via {'-'.join(p.nodes)}",
                                     list(p.nodes), eta, cost, ship))
        return out

    def _air(self, ship, current, hours_since, remaining_hours, delay) -> RouteOption | None:
        a, b = nearest_air_hub(current), nearest_air_hub(ship.destination)
        inland = 0.0 if b == ship.destination else 12.0
        air_eta = hours_since + air_hours(a, b) + AIR_HANDLING_HOURS + inland
        wait_eta = hours_since + remaining_hours + delay
        if a == b or air_eta >= wait_eta:
            return None  # flying isn't faster than waiting -> not a real option
        if ship.weight_kg <= K.AIR_FULL_MAX_KG:
            cost = freight_cost(0, ship.weight_kg, Mode.AIR) + K.AIR_HANDLING_USD
            return self._opt("air_split", f"Air-freight full shipment {a}->{b}", [a, b],
                             air_eta, cost, ship, ["air freight: approval required"])
        f = K.AIR_SPLIT_FRACTION
        cost = freight_cost(0, ship.weight_kg * f, Mode.AIR) + K.AIR_HANDLING_USD
        pen = f * penalty(ship, air_eta) + (1 - f) * penalty(ship, wait_eta)
        return self._opt(
            "air_split", f"Air-freight {int(f * 100)}% (highest value lines) {a}->{b}, rest waits",
            [a, b], max(air_eta, wait_eta), cost, ship,
            ["air freight: approval required", "ETA shown is for the remaining sea portion"],
            pen=pen,
        )

    def _expedite(self, ship, ext, hours_since, remaining_hours, delay) -> RouteOption:
        red = K.EXPEDITE_REDUCTION.get(ext.hold_code or "")
        if red is None:
            return self._opt(
                "expedite_customs", f"Expedite customs release ({ext.hold_code or 'unknown code'})",
                [ship.destination], hours_since + remaining_hours + delay, K.BROKER_FEE_USD, ship,
                [f"hold {ext.hold_code} is not expeditable or unknown - see CUS-BUL-2026-12"],
                feasible=False,
            )
        eta = hours_since + remaining_hours + delay * (1 - red)
        return self._opt("expedite_customs",
                         f"Expedited broker filing for {ext.hold_code} (~{int(red * 100)}% faster)",
                         [ship.destination], eta, K.BROKER_FEE_USD, ship)
