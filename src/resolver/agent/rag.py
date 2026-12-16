"""Retrieval over contracts, customs rules and playbooks.

Local: BM25 over markdown sections (zero cost, deterministic, testable).
M5: an AzureSearchRetriever implementing the same `search()` replaces it via config.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib import resources
from typing import Protocol

from rank_bm25 import BM25Okapi

from resolver.schemas import Citation, Extraction, Shipment
from resolver.taxonomy import PORTS, Reason

_TOKEN = re.compile(r"[a-z0-9]+")

REASON_TERMS = {
    Reason.LABOR_STRIKE: "strike labour walkout force majeure divert alternate port",
    Reason.CUSTOMS_HOLD: "customs hold release expedited broker",
    Reason.WEATHER: "severe weather force majeure",
    Reason.PORT_CONGESTION: "congestion alternate discharge port waiting demurrage",
    Reason.ROLLOVER: "rolled rollover next sailing compensation",
    Reason.EQUIPMENT_SHORTAGE: "equipment shortage waiting demurrage",
    Reason.MECHANICAL: "delay waiting demurrage",
    Reason.DOCUMENTATION: "documentation commercial invoice certificate",
    Reason.UNKNOWN: "status message format reason codes",
    Reason.NONE: "",
}


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


@dataclass
class Chunk:
    doc_id: str
    title: str
    text: str


class Retriever(Protocol):
    def search(self, query: str, k: int = 3) -> list[Citation]: ...


def load_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    root = resources.files("resolver.agent") / "knowledge"
    for f in sorted(root.iterdir(), key=lambda p: p.name):
        if not f.name.endswith(".md"):
            continue
        raw = f.read_text(encoding="utf-8")
        doc_title = raw.splitlines()[0].lstrip("# ").strip()
        m = re.search(r"^doc_id:\s*(\S+)", raw, re.M)
        doc_id = m.group(1) if m else f.name
        for sec in re.split(r"^## ", raw, flags=re.M)[1:]:
            head, _, body = sec.partition("\n")
            chunks.append(Chunk(doc_id, f"{doc_title} - {head.strip()}", body.strip()))
    return chunks


class BM25Retriever:
    def __init__(self, chunks: list[Chunk] | None = None):
        self.chunks = chunks or load_chunks()
        self.bm25 = BM25Okapi([tokenize(c.title + " " + c.text) for c in self.chunks])

    def search(self, query: str, k: int = 3) -> list[Citation]:
        scores = self.bm25.get_scores(tokenize(query))
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
        return [
            Citation(doc_id=self.chunks[i].doc_id, title=self.chunks[i].title,
                     snippet=self.chunks[i].text[:300], score=round(float(scores[i]), 3))
            for i in ranked if scores[i] > 0
        ]


def build_query(ship: Shipment, ext: Extraction) -> str:
    parts = [REASON_TERMS.get(ext.reason_code, ""), ship.carrier, ship.priority, "sla penalty"]
    if ext.hold_code:
        parts.append(f"{ext.hold_code} {ext.hold_code}")
    if ext.port:
        parts += [ext.port, PORTS.get(ext.port, "")]
    return " ".join(p for p in parts if p)
