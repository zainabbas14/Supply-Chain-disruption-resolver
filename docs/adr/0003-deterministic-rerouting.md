# ADR-003: Deterministic mitigation planning; LLM only explains

**Status:** accepted · **Date:** 2026-12-16

## Context
An LLM generating "ranked mitigation plans" can invent ports, lanes or contract terms.
Coordinators need recommendations they can audit and reproduce.

## Decision
- Options come from the lane graph (`sim/world.py`) only: wait, reroute around/away from the
  disrupted port, air split, expedite customs.
- Costs, penalties and constraints come from `agent/terms.py`; every number there is stated in a
  knowledge-base doc, and a test asserts the docs contain them.
- Ranking = `added_cost + expected_SLA_penalty`. Strike estimates are doubled and low-confidence
  extractions widened (OPS-LABOR-2026), so a stale extractor makes the plan more conservative,
  not more optimistic.
- Retrieval (BM25 locally, Azure AI Search in M5) supplies citations. The explainer (template by
  default, optional LLM) rewrites the decided ranking and is rejected if it mentions an option id
  that doesn't exist.
- All agent-path decisions are `pending_approval`; nothing is booked automatically.

## Consequences
+ Reproducible, testable recommendations; LLM failure can't corrupt the decision.
− Option space is limited to what the graph and terms encode; new mitigation types need code.
