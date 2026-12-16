from __future__ import annotations

from typing import Protocol

from resolver.config import Settings, get_settings
from resolver.schemas import ExtractionResult


class Extractor(Protocol):
    backend: str
    model_version: str

    def extract(self, text: str) -> ExtractionResult: ...


def get_extractor(settings: Settings | None = None) -> Extractor:
    s = settings or get_settings()
    if s.extractor_backend == "llm":
        from resolver.extract.llm import LLMExtractor

        return LLMExtractor(s.llm_base_url, s.llm_model, s.llm_timeout_s)
    from resolver.extract.rules import RuleExtractor

    return RuleExtractor()
