from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

SUPPORTED_LLM_PROVIDERS = {"google", "groq"}
SUPPORTED_JOB_PROVIDERS = {"adzuna", "jooble"}


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    google_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    # Ordered fallback chain, each entry "<provider>:<model>".
    llm_models: Annotated[list[str], NoDecode] = [
        "google:gemini-3.5-flash-lite",
        "groq:openai/gpt-oss-120b",
        "google:gemini-3.5-flash",
    ]
    llm_timeout_seconds: float = 60.0
    llm_attempts_per_model: int = Field(default=2, ge=1, le=5)

    adzuna_app_id: str | None = None
    adzuna_app_key: SecretStr | None = None
    jooble_api_key: SecretStr | None = None
    jobs_providers: Annotated[list[str], NoDecode] = ["adzuna", "jooble"]
    http_timeout_seconds: float = 10.0
    max_api_calls_per_run: int = Field(default=10, ge=1, le=100)
    max_tool_calls_per_search: int = Field(default=5, ge=1, le=10)
    live_fx_rates: bool = True

    data_dir: Path = Path("data")
    cache_ttl_hours: int = Field(default=72, ge=0)
    log_level: str = "INFO"

    # Agent behaviour. Defaults are justified in the README.
    max_clarify_rounds: int = Field(default=2, ge=1, le=5)
    min_relevant_postings: int = Field(default=10, ge=1)
    max_search_retries: int = Field(default=2, ge=0, le=5)
    analysis_batch_size: int = Field(default=50, ge=5, le=200)
    analysis_concurrency: int = Field(default=4, ge=1, le=16)
    max_postings: int = Field(default=400, ge=10)
    rate_limit_runs_per_minute: int = Field(default=6, ge=1)
    confidence_high_min: int = Field(default=25, ge=2)
    confidence_medium_min: int = Field(default=10, ge=1)

    @field_validator("llm_models", mode="before")
    @classmethod
    def _parse_llm_models(cls, value: object) -> object:
        models = _split_csv(value)
        for spec in models:
            provider, sep, name = spec.partition(":")
            if not sep or not name or provider not in SUPPORTED_LLM_PROVIDERS:
                raise ValueError(
                    f"Invalid LLM spec '{spec}'. Use '<provider>:<model>' with provider in "
                    f"{sorted(SUPPORTED_LLM_PROVIDERS)}."
                )
        return models

    @field_validator("jobs_providers", mode="before")
    @classmethod
    def _parse_jobs_providers(cls, value: object) -> object:
        providers = [p.lower() for p in _split_csv(value)]
        unknown = set(providers) - SUPPORTED_JOB_PROVIDERS
        if unknown:
            raise ValueError(f"Unknown job providers: {sorted(unknown)}")
        return providers

    @field_validator("confidence_medium_min")
    @classmethod
    def _check_thresholds(cls, medium: int, info) -> int:
        high = info.data.get("confidence_high_min")
        if high is not None and medium >= high:
            raise ValueError("confidence_medium_min must be lower than confidence_high_min")
        return medium

    @property
    def cache_db_path(self) -> Path:
        return self.data_dir / "cache.sqlite"

    @property
    def checkpoint_db_path(self) -> Path:
        return self.data_dir / "checkpoints.sqlite"

    @property
    def store_db_path(self) -> Path:
        return self.data_dir / "store.sqlite"

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir


@lru_cache
def get_settings() -> Settings:
    return Settings()
