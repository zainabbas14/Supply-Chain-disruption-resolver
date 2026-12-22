"""SLM extractor via any OpenAI-compatible chat endpoint (llama.cpp `llama-server` locally and on
Container Apps). Decoding is constrained with a JSON schema; output is still validated with
pydantic, and any failure falls back to the rule extractor with parse_ok=False so the pipeline
never stalls on a bad generation - and the failure rate itself becomes a monitored metric.
"""

from __future__ import annotations

import json
import math
import re
import time

import httpx
from pydantic import ValidationError

from resolver.extract.prompt import JSON_SCHEMA, build_messages
from resolver.extract.rules import RuleExtractor
from resolver.schemas import Extraction, ExtractionResult

_REASON_VALUE = re.compile(r'"reason_code"\s*:\s*"([^"]*)"')


class LLMExtractor:
    backend = "llm"

    def __init__(
        self,
        base_url: str,
        model: str = "extractor",
        timeout_s: float = 20.0,
        client: httpx.Client | None = None,
    ):
        self.model = model
        self.client = client or httpx.Client(base_url=base_url, timeout=timeout_s)
        self.fallback = RuleExtractor()
        self.model_version = model

    def _request(self, text: str) -> dict:
        r = self.client.post(
            "/chat/completions",
            json={
                "model": self.model,
                "messages": build_messages(text),
                "temperature": 0.0,
                "max_tokens": 128,
                "logprobs": True,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "extraction", "schema": JSON_SCHEMA},
                },
            },
        )
        r.raise_for_status()
        return r.json()

    @staticmethod
    def _confidence(choice: dict) -> float:
        """P(reason_code value) = product of the probabilities of the tokens that spell it.

        v1 used the geometric mean over *all* tokens; it read 1.00 on baseline and 0.99 on
        unseen strike notices, because JSON punctuation and copied fields are near-certain and
        drown out the one decision that matters. Scoring only the reason tokens fixes that.
        Falls back to the all-token geometric mean if token text isn't returned.
        """
        content = (choice.get("logprobs") or {}).get("content") or []
        toks = [t for t in content if isinstance(t, dict) and "logprob" in t]
        if not toks:
            return 0.5
        if all("token" in t for t in toks):
            text, spans, pos = "", [], 0
            for t in toks:
                spans.append((pos, pos + len(t["token"])))
                text += t["token"]
                pos += len(t["token"])
            m = _REASON_VALUE.search(text)
            if m:
                a, b = m.span(1)
                lp = [t["logprob"] for t, (s, e) in zip(toks, spans, strict=True)
                      if s < b and e > a]
                if lp:
                    return float(math.exp(sum(lp)))
        return float(math.exp(sum(t["logprob"] for t in toks) / len(toks)))

    def extract(self, text: str) -> ExtractionResult:
        t0 = time.perf_counter()
        try:
            data = self._request(text)
            choice = data["choices"][0]
            payload = json.loads(choice["message"]["content"])
            e = Extraction(**payload, confidence=self._confidence(choice))
            served = data.get("model") or self.model
            usage = data.get("usage") or {}
            return ExtractionResult(
                extraction=e, backend=self.backend, model_version=served,
                latency_ms=(time.perf_counter() - t0) * 1000,
                tokens=int(usage.get("total_tokens")
                           or usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)),
            )
        except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError,
                TypeError):
            res = self.fallback.extract(text)
            res.parse_ok = False
            res.backend = "llm->rules"
            res.latency_ms = (time.perf_counter() - t0) * 1000
            return res
