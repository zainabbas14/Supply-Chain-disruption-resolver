"""Runtime configuration. Everything comes from env vars (RESOLVER_*), so the same image runs
locally against emulators and in Azure Container Apps against real services + Managed Identity."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RESOLVER_", env_file=".env", extra="ignore")

    # storage
    blob_backend: Literal["local", "azure"] = "local"
    blob_local_root: str = ".local/blob"
    blob_connection_string: str = ""
    blob_account_url: str = ""
    blob_container: str = "resolver"

    # queue
    queue_backend: Literal["memory", "servicebus"] = "memory"
    servicebus_connection_string: str = ""
    servicebus_namespace: str = ""  # e.g. "sb-resolver.servicebus.windows.net" -> Managed Identity
    notice_queue: str = "notices"
    escalation_queue: str = "escalations"

    # models
    breach_model_uri: str = "artifacts/breach_model/bundle.joblib"
    extractor_backend: Literal["rules", "llm"] = "rules"
    llm_base_url: str = "http://localhost:8081/v1"
    llm_model: str = "extractor"
    llm_timeout_s: float = 20.0

    # gateway (M5): the API trusts x-team / x-team-token-budget only from the gateway, proven by
    # a shared secret header (APIM named value backed by Key Vault in Azure). Empty = no check.
    gateway_secret: str = ""
    # shadow revisions log to their own prefix so they never pollute the production dataset
    inference_log_prefix: str = "inference"

    # routing
    high_risk_threshold: float = 0.6
    medium_risk_threshold: float = 0.3
    unknown_extraction_escalate_value_usd: float = 250_000.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
