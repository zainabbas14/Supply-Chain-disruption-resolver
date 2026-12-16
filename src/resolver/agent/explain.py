"""Turns a decided ranking into prose for the coordinator. The explainer *never* reorders or adds
options: the template version is the default ($0, deterministic); the optional LLM version gets
the decided options as input and its output is discarded if it mentions an option id that
doesn't exist."""

from __future__ import annotations

import re

import httpx

from resolver.schemas import Citation, ExtractionResult, RouteOption


def template_explanation(
    ext: ExtractionResult, prob: float, options: list[RouteOption], cites: list[Citation]
) -> str:
    e = ext.extraction
    head = (
        f"Notice read as {e.reason_code.value}"
        + (f" at {e.port}" if e.port else "")
        + (f", hold {e.hold_code}" if e.hold_code else "")
        + (f", stated delay {e.est_delay_hours:.0f}h" if e.est_delay_hours is not None else "")
        + f" (extractor {ext.backend}, confidence {e.confidence:.2f}). "
        + f"Estimated SLA breach probability {prob:.0%}."
    )
    feasible = [o for o in options if o.feasible]
    if not feasible:
        return head + " No feasible mitigation found; escalate to a coordinator."
    best = feasible[0]
    lines = [
        head,
        f"Recommended: {best.option_id} - {best.description}: ETA {best.eta_hours:.0f}h, "
        f"added cost ${best.added_cost_usd:,.0f}, expected penalty "
        f"${best.expected_penalty_usd:,.0f} (total ${best.total_score_usd:,.0f}).",
    ]
    for o in feasible[1:3]:
        lines.append(
            f"Alternative {o.option_id} - {o.description}: total ${o.total_score_usd:,.0f}."
        )
    notes = sorted({n for o in options for n in o.notes})
    if notes:
        lines.append("Notes: " + "; ".join(notes) + ".")
    if cites:
        lines.append("Sources: " + ", ".join(f"{c.doc_id} ({c.title})" for c in cites) + ".")
    lines.append("Awaiting coordinator approval before any booking.")
    return "\n".join(lines)


class LLMExplainer:
    """Optional: rephrase the template with an OpenAI-compatible model. Guarded."""

    def __init__(self, base_url: str, model: str, timeout_s: float = 20.0):
        self.client = httpx.Client(base_url=base_url, timeout=timeout_s)
        self.model = model

    def __call__(self, ext, prob, options, cites) -> str:
        base = template_explanation(ext, prob, options, cites)
        try:
            r = self.client.post("/chat/completions", json={
                "model": self.model, "temperature": 0.2, "max_tokens": 300,
                "messages": [
                    {"role": "system", "content": (
                        "Rewrite this logistics triage summary for a busy coordinator in <=5 "
                        "sentences. Do not change numbers, option ids or the recommendation. "
                        "Do not add options.")},
                    {"role": "user", "content": base},
                ],
            })
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"].strip()
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            return base
        valid = {o.option_id for o in options}
        if set(re.findall(r"opt-\d+", text)) - valid:
            return base
        return text
