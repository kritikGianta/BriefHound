import json
import re
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from langgraph.store.memory import InMemoryStore

from briefhound.runtime import AgentRuntime
from briefhound.web import SAMPLES_DIR, create_app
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


def test_plan_review_over_http_accepts_edited_fields(client):
    events = sse_events(
        client.post(
            "/api/runs",
            json={"request": "Data Analyst, Bangalore", "user_id": "web3", "review_plan": True},
        )
    )
    assert events[-1]["type"] == "interrupt" and events[-1]["kind"] == "plan_review"
    assert {"step"} <= {e["type"] for e in events}
    thread_id = events[-1]["thread_id"]
    resumed = sse_events(
        client.post(
            f"/api/runs/{thread_id}/resume",
            json={
                "answer": {
                    "title_variants": ["Data Analyst", "BI Analyst"],
                    "exclude_terms": ["data entry"],
                },
                "user_id": "web3",
            },
        )
    )
    brief = resumed[-1]["brief"]
    assert brief["run_notes"]["plan_review"]["changes"] == [
        "Titles: Data Analyst -> Data Analyst, BI Analyst",
        "Left out titles with: none -> data entry",
    ]
    assert all(insight["posting_ids"] for insight in brief["insights"])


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


def test_framing_is_blocked_unless_a_site_is_allowed(client):
    page = client.get("/")
    assert page.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]

    # A Hugging Face Space shows the app in a frame on huggingface.co.
    client.app.state.frame_ancestors = "https://huggingface.co"
    page = client.get("/")
    assert "x-frame-options" not in page.headers
    assert "frame-ancestors https://huggingface.co" in page.headers["content-security-policy"]


def test_frontend_is_served_with_csp_safe_assets(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    html = page.text
    # The CSP forbids inline scripts and styles, so the page must load everything from files.
    assert "<script>" not in html and " style=" not in html and "onclick=" not in html
    for asset in ("/assets/landing.js", "/assets/styles.css", "/assets/favicon.svg"):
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
    assert client.get("/assets/landing.js").headers["cache-control"] == "no-cache"


def test_landing_page_is_marketing_and_the_workspace_is_separate(client):
    landing = client.get("/").text
    workspace = client.get("/app")
    assert workspace.status_code == 200
    app_html = workspace.text
    assert "<script>" not in app_html and " style=" not in app_html and "onclick=" not in app_html
    # The landing page only links to the product; the forms live on /app.
    assert 'href="/app"' in landing
    assert "data-panel" not in landing and 'id="request-form"' not in landing
    for element in ('id="request-form"', 'id="clarify-form"', 'id="plan-form"', 'id="agent-graph"'):
        assert element in app_html, element
    for module in ("/assets/app.js", "/assets/graph.js"):
        response = client.get(module)
        assert response.status_code == 200 and "javascript" in response.headers["content-type"]


def test_workspace_graph_drawing_matches_the_compiled_graph(client):
    """The SVG in app.html is drawn by hand; it must name exactly the StateGraph's nodes and
    edges, so the live view can never show a step the agent does not have (or miss one)."""
    html = client.get("/app").text
    compiled = client.app.state.runtime.graph.get_graph()
    drawn_nodes = set(re.findall(r'data-node="([a-z_]+)"', html))
    assert drawn_nodes == set(compiled.nodes)
    drawn_edges = {tuple(e.split(">")) for e in re.findall(r'data-edge="([a-z_]+>[a-z_]+)"', html)}
    assert drawn_edges == {(e.source, e.target) for e in compiled.edges}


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
    for page in ("/", "/app", "/briefs"):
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


class _FactParser(HTMLParser):
    """Collects (fact, text) for every element carrying data-fact="<sample>:<path>"."""

    def __init__(self):
        super().__init__()
        self.stack: list[list] = []
        self.facts: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        fact = dict(attrs).get("data-fact")
        self.stack.append([tag, fact, []])

    def handle_endtag(self, tag):
        while self.stack:
            open_tag, fact, parts = self.stack.pop()
            if fact:
                self.facts.append((fact, " ".join("".join(parts).split())))
            if self.stack:
                self.stack[-1][2].extend(parts)
            if open_tag == tag:
                break

    def handle_data(self, data):
        if self.stack:
            self.stack[-1][2].append(data)


def _resolve(sample: str, path: str):
    folder = SAMPLES_DIR / sample
    root, _, rest = path.partition(".")
    if root == "interaction":
        value = json.loads((folder / "interaction.json").read_text(encoding="utf-8"))
        path = rest
    else:
        value = json.loads((folder / "brief.json").read_text(encoding="utf-8"))
    for part in path.split("."):
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def _renderings(value: float) -> set[str]:
    """Ways the landing page may print a number: 90, 142,500, 142.5K, 15.25 lakh, 29%."""
    out = {f"{value:,.0f}", str(round(value))}
    if value >= 1000:
        out |= {f"{value / 1000:.1f}".rstrip("0").rstrip(".") + "K", f"{round(value / 1000)}K"}
    if value >= 100_000:
        out.add(f"{value / 100_000:.2f} lakh")
    if 0 < value <= 1:
        out.add(f"{round(value * 100)}%")
    return out


def test_landing_numbers_come_from_the_saved_samples(client):
    """Every figure on the landing page is tagged with the sample value it quotes. If the samples
    are regenerated, this fails until the page is updated, so the page never shows stale data."""
    parser = _FactParser()
    parser.feed(client.get("/").text)
    assert len(parser.facts) >= 30
    for fact, text in parser.facts:
        sample, _, path = fact.partition(":")
        value = _resolve(sample, path)
        if isinstance(value, int | float) and not isinstance(value, bool):
            assert any(r in text for r in _renderings(value)), (fact, text, value)
        else:
            needle, haystack = text.casefold(), str(value).casefold()
            assert needle and needle in haystack, (fact, text, value)


def test_without_api_keys_the_site_runs_and_searches_explain_the_setup(tmp_path, monkeypatch):
    from briefhound.config import Settings
    from briefhound.runtime import create_runtime

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        live_fx_rates=False,
        google_api_key=None,
        groq_api_key=None,
        adzuna_app_id=None,
        adzuna_app_key=None,
        jooble_api_key=None,
    )
    monkeypatch.setattr("briefhound.web.get_settings", lambda: settings)
    with TestClient(create_app(lambda _s: create_runtime(settings))) as client:
        health = client.get("/api/health").json()
        assert health["status"] == "ok" and health["configured"] is False
        assert len(health["setup"]["missing"]) == 2
        assert ".env" in health["setup"]["steps"]

        for page in ("/", "/app", "/briefs", "/api/samples", "/api/runs?user_id=judge"):
            assert client.get(page).status_code == 200, page

        started = client.post("/api/runs", json={"request": "Data Analyst, Pune"})
        assert started.status_code == 503
        detail = started.json()["detail"]
        assert "cannot search" in detail and "copy .env.example" in detail
        assert "docker compose up -d" in detail
        resumed = client.post("/api/runs/abc/resume", json={"answer": "Austin"})
        assert resumed.status_code == 503


def test_cli_without_api_keys_prints_the_setup_steps(tmp_path, monkeypatch, capsys):
    from briefhound import cli
    from briefhound.config import Settings

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        google_api_key=None,
        groq_api_key=None,
        adzuna_app_id=None,
        adzuna_app_key=None,
        jooble_api_key=None,
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(["Data Analyst, Pune"]) == 2
    err = capsys.readouterr().err
    assert "API keys are missing" in err and "copy .env.example" in err
