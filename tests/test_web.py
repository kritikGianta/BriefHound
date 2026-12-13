import json
import re

import pytest
from fastapi.testclient import TestClient
from langgraph.store.memory import InMemoryStore

from briefhound.runtime import AgentRuntime
from briefhound.web import create_app
from tests.fakes import FakeProvider, make_posting


@pytest.fixture
def client(make_graph, settings, monkeypatch):
    provider = FakeProvider(
        postings_for=lambda q, p: (
            [make_posting(i, q.title, salary=(1_000_000, 1_500_000)) for i in range(30)]
            if p == 1
            else []
        )
    )
    store = InMemoryStore()
    graph, deps = make_graph(providers=[provider], store=store)
    monkeypatch.setattr("briefhound.web.get_settings", lambda: deps.settings)
    app = create_app(
        lambda _s: AgentRuntime(settings=deps.settings, deps=deps, graph=graph, store=store)
    )
    with TestClient(app) as test_client:
        yield test_client


def sse_events(response) -> list[dict]:
    events = []
    for block in response.text.split("\n\n"):
        data = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if data:
            events.append(json.loads(data[0]))
    return events


def test_health_and_config(client):
    health = client.get("/api/health").json()
    assert health["status"] == "ok" and health["models"] == ["fake:model"]
    assert client.get("/api/config").json()["max_clarify_rounds"] == 2


def test_clear_run_streams_to_completion_and_downloads(client):
    response = client.post(
        "/api/runs", json={"request": "Data Analyst, Bangalore", "user_id": "web1"}
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    events = sse_events(response)
    assert events[-1]["type"] == "complete"
    thread_id = events[0]["thread_id"]

    assert client.get(f"/api/runs/{thread_id}").json()["status"] == "complete"
    assert client.get(f"/api/runs/{thread_id}/brief.json").json()["role"] == "Data Analyst"
    markdown = client.get(f"/api/runs/{thread_id}/brief.md")
    assert markdown.text.startswith("# Talent Market Brief")
    assert "attachment" in markdown.headers["content-disposition"]


def test_ambiguous_run_pauses_and_resumes_over_http(client):
    events = sse_events(
        client.post("/api/runs", json={"request": "Engineer, Texas", "user_id": "web2"})
    )
    assert events[-1]["type"] == "interrupt"
    thread_id = events[-1]["thread_id"]
    assert client.get(f"/api/runs/{thread_id}?user_id=web2").json()["status"] == "awaiting_input"

    resumed = sse_events(
        client.post(
            f"/api/runs/{thread_id}/resume",
            json={"answer": "Software engineer, Austin", "user_id": "web2"},
        )
    )
    assert resumed[-1]["type"] == "complete"
    again = client.post(f"/api/runs/{thread_id}/resume", json={"answer": "x"})
    assert again.status_code == 409


def test_validation_and_not_found(client):
    assert client.post("/api/runs", json={"request": "x"}).status_code == 422
    assert (
        client.post("/api/runs", json={"request": "Data Analyst", "user_id": "bad id!"}).status_code
        == 422
    )
    assert client.get("/api/runs/unknown").status_code == 404
    assert client.get("/api/runs/unknown/brief.json").status_code == 404
    assert client.get("/api/runs/bad%20id").status_code == 400


def test_preferences_round_trip(client):
    sse_events(
        client.post(
            "/api/runs", json={"request": "Data Analyst, Bangalore in EUR", "user_id": "pref1"}
        )
    )
    prefs = client.get("/api/preferences/pref1").json()
    assert prefs["defaults"]["currency"] == "EUR"
    assert prefs["recent_searches"]
    assert client.delete("/api/preferences/pref1").status_code == 204
    assert client.get("/api/preferences/pref1").json()["defaults"] == {}


def test_rate_limit(client):
    client.app.state.limiter.per_minute = 1
    assert client.post("/api/runs", json={"request": "Data Analyst, Bangalore"}).status_code == 200
    assert client.post("/api/runs", json={"request": "Data Analyst, Bangalore"}).status_code == 429


def test_security_headers_and_graph(client):
    response = client.get("/api/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "clarify" in client.get("/api/graph").text


def test_frontend_is_served_with_csp_safe_assets(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    html = page.text
    # The CSP forbids inline scripts and styles, so the page must load everything from files.
    assert "<script>" not in html and " style=" not in html and "onclick=" not in html
    for asset in ("/assets/app.js", "/assets/styles.css", "/assets/favicon.svg"):
        response = client.get(asset)
        assert response.status_code == 200, asset
    # Photos are self-hosted (img-src 'self') and must carry a real image type under nosniff.
    photos = re.findall(r"/assets/photos/[\w-]+\.webp", html)
    assert len(photos) >= 3
    for photo in photos:
        response = client.get(photo)
        assert response.status_code == 200, photo
        assert response.headers["content-type"] == "image/webp", photo
    assert "script-src" not in page.headers["content-security-policy"]  # falls back to 'self'
    # Unversioned pages and assets are revalidated, so a redeploy is never hidden by the cache.
    assert page.headers["cache-control"] == "no-cache"
    assert client.get("/assets/app.js").headers["cache-control"] == "no-cache"


def test_briefs_page_is_served_with_its_modules(client):
    page = client.get("/briefs")
    assert page.status_code == 200
    html = page.text
    assert "<script>" not in html and " style=" not in html and "onclick=" not in html
    assert 'id="brief"' in html and 'id="history-list"' in html
    assert 'id="brief"' not in client.get("/").text  # the brief lives only on /briefs
    for module in ("/assets/briefs.js", "/assets/brief.js", "/assets/core.js"):
        response = client.get(module)
        assert response.status_code == 200, module
        assert "javascript" in response.headers["content-type"], module


def test_animation_library_is_self_hosted(client):
    # GSAP is vendored so the CSP can stay script-src 'self' (no CDN).
    for page in ("/", "/briefs"):
        html = client.get(page).text
        assert '<script defer src="/assets/vendor/gsap/gsap.min.js"></script>' in html, page
        assert "cdn." not in html and "unpkg" not in html, page
    for path in ("gsap.min.js", "ScrollTrigger.min.js"):
        response = client.get(f"/assets/vendor/gsap/{path}")
        assert response.status_code == 200 and "javascript" in response.headers["content-type"]
    assert client.get("/assets/motion.js").status_code == 200


def test_history_lists_a_users_runs_newest_first(client):
    clear = sse_events(
        client.post("/api/runs", json={"request": "Data Analyst, Bangalore", "user_id": "hist"})
    )
    paused = sse_events(client.post("/api/runs", json={"request": "Engineer", "user_id": "hist"}))
    sse_events(client.post("/api/runs", json={"request": "Data Analyst, Pune", "user_id": "other"}))

    runs = client.get("/api/runs?user_id=hist").json()
    assert [r["thread_id"] for r in runs] == [paused[-1]["thread_id"], clear[0]["thread_id"]]
    assert runs[0]["status"] == "awaiting_input" and runs[0]["request"] == "Engineer"
    done = runs[1]
    assert done["status"] == "complete" and done["role"] == "Data Analyst"
    assert done["postings"] > 0 and done["hiring_outlook"]
    assert client.get("/api/runs?user_id=nobody").json() == []
    assert client.get("/api/runs?user_id=bad id!").status_code == 400


def test_samples_listing(client):
    samples = client.get("/api/samples").json()
    names = {s["name"] for s in samples}
    assert {"clear-data-analyst-bangalore", "ambiguous-engineer-texas"} <= names
    detail = client.get("/api/samples/ambiguous-engineer-texas").json()
    assert detail["interaction"]["clarifications"]
    assert client.get("/api/samples/nope").status_code == 404
