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


NO_KEYS = dict(
    google_api_key=None,
    groq_api_key=None,
    adzuna_app_id=None,
    adzuna_app_key=None,
    jooble_api_key=None,
)


def test_missing_keys_names_what_stops_a_search():
    assert make(**NO_KEYS).missing_keys() == [
        "No language model key (GOOGLE_API_KEY or GROQ_API_KEY).",
        "No job data key (ADZUNA_APP_ID with ADZUNA_APP_KEY, or JOOBLE_API_KEY).",
    ]
    ready = make(**{**NO_KEYS, "groq_api_key": "g", "jooble_api_key": "j"})
    assert ready.missing_keys() == []
    # Blank values (an untouched .env.example) and half an Adzuna pair do not count.
    blank = make(**{**NO_KEYS, "google_api_key": "  ", "adzuna_app_id": "id"})
    assert len(blank.missing_keys()) == 2
    # A key only counts for providers that are actually in use.
    unused = make(
        **{**NO_KEYS, "google_api_key": "k", "jooble_api_key": "j"},
        llm_models="groq:openai/gpt-oss-120b",
        jobs_providers="adzuna",
    )
    assert len(unused.missing_keys()) == 2


def test_frame_ancestors_accepts_only_https_origins():
    assert Settings(_env_file=None).frame_ancestors == "'none'"
    allowed = Settings(
        _env_file=None, frame_ancestors=" https://huggingface.co  https://*.hf.space "
    )
    assert allowed.frame_ancestors == "https://huggingface.co https://*.hf.space"
    for bad in ("*", "http://example.com", "https://a.com; script-src *", "javascript:alert(1)"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, frame_ancestors=bad)
