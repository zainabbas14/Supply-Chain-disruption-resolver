"""SLM extractor via any OpenAI-compatible chat endpoint (llama.cpp `llama-server` locally and on
Container Apps). Decoding is constrained with a JSON schema; output is still validated with
pydantic, and any failure falls back to the rule extractor with parse_ok=False so the pipeline
never stalls on a bad generation - and the failure rate itself becomes a monitored metric.
"""

from __future__ import annotations

import json
import math
import time

import httpx
from pydantic import ValidationError

from resolver.extract.prompt import JSON_SCHEMA, build_messages
from resolver.extract.rules import RuleExtractor
from resolver.schemas import Extraction, ExtractionResult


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
        """Geometric-mean token probability of the generation. Not calibrated by itself; M6
        tracks its distribution as a drift signal and M2-eval reports its reliability."""
        content = (choice.get("logprobs") or {}).get("content") or []
        lps = [t["logprob"] for t in content if isinstance(t, dict) and "logprob" in t]
        if not lps:
            return 0.5
        return float(math.exp(sum(lps) / len(lps)))

    def extract(self, text: str) -> ExtractionResult:
        t0 = time.perf_counter()
        try:
            data = self._request(text)
            choice = data["choices"][0]
            payload = json.loads(choice["message"]["content"])
            e = Extraction(**payload, confidence=self._confidence(choice))
            served = data.get("model") or self.model
            return ExtractionResult(
                extraction=e, backend=self.backend, model_version=served,
                latency_ms=(time.perf_counter() - t0) * 1000,
            )
        except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError, ValidationError,
                TypeError):
            res = self.fallback.extract(text)
            res.parse_ok = False
            res.backend = "llm->rules"
            res.latency_ms = (time.perf_counter() - t0) * 1000
            return res
