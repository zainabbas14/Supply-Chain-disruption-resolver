"""Static lane network. Shared by the simulator (to plan shipments) and the rerouting agent (to
find alternatives) - so the agent can only propose routes that physically exist in the world."""

from __future__ import annotations

import heapq
from dataclasses import dataclass

from resolver.taxonomy import Mode

# (a, b, transit_hours) - bidirectional ocean legs, roughly realistic sailing times
OCEAN_LEGS: list[tuple[str, str, float]] = [
    ("CNSHA", "CNNGB", 14),
    ("CNSHA", "SGSIN", 120),
    ("CNNGB", "SGSIN", 115),
    ("SGSIN", "INNSA", 140),
    ("SGSIN", "AEJEA", 170),
    ("INNSA", "PKKHI", 50),
    ("AEJEA", "PKKHI", 40),
    ("INNSA", "AEJEA", 70),
    ("AEJEA", "NLRTM", 430),
    ("SGSIN", "NLRTM", 550),
    ("PKKHI", "NLRTM", 460),
    ("SGSIN", "DEHAM", 575),  # direct Asia-North Europe calls, so NLRTM isn't a single point
    ("AEJEA", "DEHAM", 455),  # of failure for the whole region
    ("SGSIN", "GBFXT", 565),
    ("AEJEA", "GBFXT", 445),
    ("NLRTM", "DEHAM", 30),
    ("NLRTM", "GBFXT", 20),
    ("DEHAM", "GBFXT", 40),
    ("CNSHA", "USLAX", 330),
    ("CNNGB", "USLGB", 340),
    ("USLAX", "USLGB", 6),
    ("NLRTM", "USNYC", 220),
    ("DEHAM", "USNYC", 240),
]

ROAD_LEGS: list[tuple[str, str, float]] = [
    ("CNSHA", "CNNGB", 5),
    ("USLAX", "USLGB", 2),
    ("USLAX", "USNYC", 110),
    ("USLGB", "USNYC", 112),
    ("NLRTM", "DEHAM", 8),
    ("AEJEA", "PKKHI", 30),  # truck + short sea, simplified
]

AIR_HUBS = (
    "CNSHA", "SGSIN", "AEJEA", "PKKHI", "INNSA", "NLRTM", "DEHAM", "GBFXT", "USLAX", "USNYC",
)

# USD per kg per 100 transit-hours (ocean/road) or flat per kg (air)
RATE_PER_KG = {Mode.OCEAN: 0.12, Mode.ROAD: 0.35, Mode.AIR: 4.5}
AIR_HANDLING_HOURS = 24.0


@dataclass(frozen=True)
class Path:
    nodes: tuple[str, ...]
    hours: float
    mode: Mode

    @property
    def via(self) -> str | None:
        return self.nodes[1] if len(self.nodes) > 2 else None


def _graph(mode: Mode) -> dict[str, list[tuple[str, float]]]:
    g: dict[str, list[tuple[str, float]]] = {}
    if mode is Mode.AIR:
        for a in AIR_HUBS:
            for b in AIR_HUBS:
                if a != b:
                    g.setdefault(a, []).append((b, air_hours(a, b)))
        return g
    legs = OCEAN_LEGS if mode is Mode.OCEAN else ROAD_LEGS
    for a, b, h in legs:
        g.setdefault(a, []).append((b, h))
        g.setdefault(b, []).append((a, h))
    return g


def air_hours(a: str, b: str) -> float:
    # crude: same-region hops are short, intercontinental long
    region = {
            "CNSHA": 0, "CNNGB": 0, "SGSIN": 1, "INNSA": 2, "PKKHI": 2, "AEJEA": 2,
        "NLRTM": 3, "DEHAM": 3, "GBFXT": 3, "USLAX": 4, "USLGB": 4, "USNYC": 5,
    }
    d = abs(region[a] - region[b])
    return 6.0 + 7.0 * d


_GRAPHS = {m: _graph(m) for m in Mode}


def shortest_path(
    origin: str, destination: str, mode: Mode, avoid: frozenset[str] = frozenset()
) -> Path | None:
    """Dijkstra on transit hours. `avoid` nodes are removed (except origin/destination)."""
    g = _GRAPHS[mode]
    if origin not in g or destination not in g:
        return None
    dist = {origin: 0.0}
    prev: dict[str, str] = {}
    pq = [(0.0, origin)]
    while pq:
        d, u = heapq.heappop(pq)
        if u == destination:
            break
        if d > dist.get(u, float("inf")):
            continue
        for v, w in g.get(u, []):
            if v in avoid and v != destination:
                continue
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v], prev[v] = nd, u
                heapq.heappush(pq, (nd, v))
    if destination not in dist:
        return None
    nodes = [destination]
    while nodes[-1] != origin:
        nodes.append(prev[nodes[-1]])
    return Path(tuple(reversed(nodes)), dist[destination], mode)


def freight_cost(path_hours: float, weight_kg: float, mode: Mode) -> float:
    if mode is Mode.AIR:
        return weight_kg * RATE_PER_KG[Mode.AIR]
    return weight_kg * RATE_PER_KG[mode] * path_hours / 100.0


def nearest_air_hub(port: str) -> str:
    if port in AIR_HUBS:
        return port
    return {"CNNGB": "CNSHA", "USLGB": "USLAX"}.get(port, "SGSIN")
