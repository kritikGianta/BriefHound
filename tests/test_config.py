import pytest
from pydantic import ValidationError

from briefhound.config import Settings


def make(**env) -> Settings:
    return Settings(_env_file=None, **env)


def test_csv_lists_are_parsed():
    s = make(llm_models="google:a, groq:b/c", jobs_providers="Adzuna,jooble")
    assert s.llm_models == ["google:a", "groq:b/c"]
    assert s.jobs_providers == ["adzuna", "jooble"]


def test_env_vars_are_read(monkeypatch):
    monkeypatch.setenv("JOBS_PROVIDERS", "adzuna")
    monkeypatch.setenv("LLM_MODELS", "groq:openai/gpt-oss-120b")
    s = make()
    assert s.jobs_providers == ["adzuna"]
    assert s.llm_models == ["groq:openai/gpt-oss-120b"]


@pytest.mark.parametrize("spec", ["gemini-3.5-flash", "openai:gpt", "google:"])
def test_invalid_llm_spec_rejected(spec):
    with pytest.raises(ValidationError):
        make(llm_models=spec)


def test_unknown_job_provider_rejected():
    with pytest.raises(ValidationError):
        make(jobs_providers="indeed")


def test_confidence_thresholds_must_be_ordered():
    with pytest.raises(ValidationError):
        make(confidence_high_min=10, confidence_medium_min=10)


def test_secrets_are_masked():
    s = make(google_api_key="super-secret")
    assert "super-secret" not in repr(s)
    assert s.google_api_key.get_secret_value() == "super-secret"


def test_data_paths(tmp_path):
    s = make(data_dir=tmp_path / "d")
    assert s.ensure_data_dir().exists()
    assert s.cache_db_path.parent == s.data_dir
