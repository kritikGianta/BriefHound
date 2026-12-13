"""HTTP retry policy, provider parsing, the fallback chain, caching and the search tool."""

import pytest
import requests

from briefhound.jobs.cache import ResponseCache
from briefhound.jobs.countries import currency_for, to_country_code
from briefhound.jobs.http import ProviderError, request_json
from briefhound.jobs.providers import AdzunaProvider, JoobleProvider, SearchQuery, clean_text
from briefhound.jobs.service import CallBudget, JobSearchService
from briefhound.jobs.tools import make_search_tool
from tests.fakes import FakeProvider, make_posting

QUERY = SearchQuery(title="Data Analyst", location="Bangalore", country="in")


class FakeResponse:
    def __init__(self, status: int, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def call(session, **kw):
    sleeps: list[float] = []
    result = request_json(
        session,
        "GET",
        "https://api.example.com/x?app_key=SECRET",
        provider="adzuna",
        timeout=10,
        sleep=sleeps.append,
        **kw,
    )
    return result, sleeps


# --- HTTP -------------------------------------------------------------------------------------


def test_429_is_retried_with_backoff_honouring_retry_after():
    session = FakeSession(
        FakeResponse(429, headers={"Retry-After": "3"}),
        FakeResponse(429),
        FakeResponse(200, {"ok": True}),
    )
    result, sleeps = call(session)
    assert result == {"ok": True}
    assert sleeps == [3.0, 2.0]


def test_timeouts_exhaust_three_attempts_then_raise_without_leaking_url():
    session = FakeSession(*[requests.Timeout("https://api.example.com/x?app_key=SECRET")] * 3)
    with pytest.raises(ProviderError) as info:
        call(session)
    assert info.value.kind == "timeout"
    assert session.calls == 3
    assert "SECRET" not in str(info.value)


def test_server_errors_retry_and_auth_errors_do_not():
    result, _ = call(FakeSession(FakeResponse(503), FakeResponse(200, [1])))
    assert result == [1]
    auth = FakeSession(FakeResponse(401), FakeResponse(200, {}))
    with pytest.raises(ProviderError) as info:
        call(auth)
    assert info.value.kind == "auth" and auth.calls == 1


def test_non_json_body_is_a_bad_response():
    with pytest.raises(ProviderError) as info:
        call(FakeSession(FakeResponse(200, ValueError("not json"))))
    assert info.value.kind == "bad_response"


# --- Providers --------------------------------------------------------------------------------


def test_adzuna_parse_marks_predicted_salaries_and_skips_malformed_items():
    raw = {
        "count": 201,
        "results": [
            {
                "id": "1",
                "title": "Data <b>Analyst</b>",
                "company": {"display_name": "Acme"},
                "location": {"display_name": "Bangalore, Karnataka"},
                "description": "SQL &amp; Excel",
                "redirect_url": "https://adzuna/1",
                "created": "2026-12-01T07:05:49Z",
                "salary_min": 1200000,
                "salary_max": 2000000,
                "salary_is_predicted": "0",
            },
            {"id": "2", "title": "Data Analyst", "salary_min": 900000, "salary_is_predicted": "1"},
            {"title": "no id"},
        ],
    }
    postings, total = AdzunaProvider("id", "key").parse(raw, QUERY)
    assert total == 201
    assert [p.id for p in postings] == ["adzuna:1", "adzuna:2"]
    first, second = postings
    assert first.title == "Data Analyst" and first.description == "SQL & Excel"
    assert first.salary_currency == "INR" and not first.salary_is_estimate
    assert second.salary_is_estimate
    assert first.created.year == 2026


def test_adzuna_rejects_unsupported_country_without_network():
    with pytest.raises(ProviderError) as info:
        AdzunaProvider("id", "key").fetch_page(SearchQuery("x", "", "ae"), 1)
    assert info.value.kind == "unsupported"


def test_jooble_parse_salary_text_and_location_formatting():
    raw = {
        "totalCount": 2,
        "jobs": [
            {
                "id": -40,
                "title": "Software Engineer",
                "location": "Austin, TX",
                "snippet": "&nbsp;Python",
                "salary": "$140k - $210k",
                "company": "Initech",
                "link": "https://j/1",
                "updated": "2099-12-04T00:00:00.0000000",
                "type": "Full-time",
            },
            {"id": 41, "title": "Old job", "updated": "2000-01-01T00:00:00", "salary": ""},
        ],
    }
    query = SearchQuery("Software Engineer", "Austin, TX", "us", max_days_old=30)
    postings, total = JoobleProvider("k").parse(raw, query)
    assert total == 2 and len(postings) == 1  # stale posting filtered out
    job = postings[0]
    assert (job.salary_min, job.salary_max, job.salary_currency) == (140_000, 210_000, "USD")
    assert job.id == "jooble:-40"
    assert JoobleProvider._location(SearchQuery("x", "Bangalore", "in")) == "Bangalore, India"
    assert JoobleProvider._location(SearchQuery("x", "", "gb")) == "United Kingdom"


def test_clean_text_and_country_helpers():
    assert clean_text("<p>Hello&nbsp;<b>World</b></p>") == "Hello World"
    assert to_country_code("India") == "in"
    assert to_country_code("UK") == "gb"
    assert to_country_code("usa") == "us"
    assert to_country_code("Atlantis") is None
    assert currency_for("in") == "INR" and currency_for(None) == "USD"


# --- Service, cache, budget -------------------------------------------------------------------


def _three_postings(query, page):
    return [make_posting(i) for i in range(3)] if page == 1 else []


def test_fallback_to_next_provider_on_error_and_on_empty_results():
    broken = FakeProvider("adzuna", errors=[ProviderError("adzuna", "rate_limit", "HTTP 429")])
    backup = FakeProvider("jooble", postings_for=_three_postings)
    outcome = JobSearchService([broken, backup]).search(QUERY)
    assert outcome.provider == "jooble" and len(outcome.postings) == 3
    assert outcome.providers_tried == ["adzuna", "jooble"]
    assert "429" in outcome.errors[0]

    empty = FakeProvider("adzuna")
    outcome = JobSearchService(
        [empty, FakeProvider("jooble", postings_for=_three_postings)]
    ).search(QUERY)
    assert outcome.provider == "jooble"


def test_unsupported_country_skips_provider():
    adzuna = FakeProvider("adzuna", countries={"us"}, postings_for=_three_postings)
    jooble = FakeProvider("jooble", postings_for=_three_postings)
    outcome = JobSearchService([adzuna, jooble]).search(QUERY)
    assert outcome.provider == "jooble" and not adzuna.calls


def test_cache_serves_repeat_queries_without_api_calls(tmp_path):
    provider = FakeProvider(postings_for=_three_postings)
    service = JobSearchService([provider], ResponseCache(tmp_path / "c.sqlite", ttl_seconds=3600))
    first = service.search(QUERY)
    second = service.search(QUERY)
    assert (first.api_calls, first.cache_hits) == (1, 0)
    assert (second.api_calls, second.cache_hits) == (0, 1)
    assert len(provider.calls) == 1
    assert [p.id for p in second.postings] == [p.id for p in first.postings]


def test_cache_expiry_and_disabled_cache(tmp_path):
    cache = ResponseCache(tmp_path / "c.sqlite", ttl_seconds=0)
    cache.set("ns", {"a": 1}, {"x": 1})
    assert cache.get("ns", {"a": 1}) is None


def test_pagination_stops_early_and_respects_budget():
    provider = FakeProvider(
        postings_for=lambda q, p: [make_posting(p * 100 + i) for i in range(50)]
    )
    service = JobSearchService([provider], max_pages_per_query=4)
    outcome = service.search(QUERY, max_results=120)
    assert len(provider.calls) == 3 and len(outcome.postings) == 120

    budget = CallBudget(1)
    outcome = JobSearchService(
        [FakeProvider(postings_for=lambda q, p: [make_posting(i) for i in range(50)])]
    ).search(QUERY, max_results=200, budget=budget)
    assert outcome.api_calls == 1 and budget.remaining == 0
    assert any("budget" in e for e in outcome.errors)


def test_search_tool_returns_summary_to_model_and_outcome_as_artifact():
    tool = make_search_tool(JobSearchService([FakeProvider(postings_for=_three_postings)]))
    message = tool.invoke(
        {
            "name": "search_jobs",
            "id": "1",
            "type": "tool_call",
            "args": {
                "title": "Data Analyst",
                "location": "Bangalore",
                "country": "India",
                "max_days_old": 365,
            },
        }
    )
    assert "Found 3 postings" in message.content
    assert message.artifact.query.country == "in"
    assert message.artifact.query.max_days_old == 90
    bad = tool.invoke(
        {
            "name": "search_jobs",
            "id": "2",
            "type": "tool_call",
            "args": {"title": "x", "country": "Atlantis"},
        }
    )
    assert "Unknown country" in bad.content and not bad.artifact.postings
