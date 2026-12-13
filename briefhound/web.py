"""FastAPI app: a JSON + Server-Sent Events API and the static frontend.

Runs execute in a worker thread and push events into a queue; the HTTP response streams them as
SSE with keep-alive comments. If the browser disconnects the run still finishes and is saved by
the checkpointer, so GET /api/runs/{id} can recover it.
"""

import asyncio
import json
import logging
import mimetypes
import queue
import re
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from briefhound import __version__
from briefhound.config import SETUP_STEPS, Settings, get_settings
from briefhound.logging_setup import configure_logging
from briefhound.nodes import PREFERENCES_KEY, _prefs_namespace
from briefhound.runner import AgentRunner
from briefhound.runtime import AgentRuntime, create_runtime

log = logging.getLogger(__name__)

# Slim base images ship without a full MIME table; the frontend serves WebP photos.
mimetypes.add_type("image/webp", ".webp")

ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT / "frontend"
SAMPLES_DIR = ROOT / "samples"
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
KEEPALIVE_SECONDS = 15


class StartRun(BaseModel):
    request: str = Field(min_length=3, max_length=300)
    user_id: str = Field(default="anonymous", pattern=ID_PATTERN)
    review_plan: bool = Field(
        default=False, description="Pause once so the user can approve or edit the search plan."
    )


PlanEdit = str | int | bool | list[str]


class ResumeRun(BaseModel):
    answer: bool | str | list[str] | dict[str, PlanEdit] = Field(
        description="At a clarify pause: the answer(s) as text, a list or {question: answer}. "
        'At a plan_review pause: true or "approve", or the edited fields, e.g. '
        '{"title_variants": ["Data Analyst"], "location": "Pune", "max_days_old": 14}.'
    )
    user_id: str = Field(default="anonymous", pattern=ID_PATTERN)


class RateLimiter:
    """Sliding-window limit on run starts per client, protecting the API quotas."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return False
            hits.append(now)
            return True


def _sse(events: Iterator[dict]) -> StreamingResponse:
    channel: queue.Queue = queue.Queue()

    def pump() -> None:
        try:
            for event in events:
                channel.put(event)
        except Exception:  # noqa: BLE001
            log.exception("Event stream failed")
            channel.put({"type": "error", "message": "The run stopped unexpectedly."})
        finally:
            channel.put(None)

    threading.Thread(target=pump, daemon=True, name="briefhound-run").start()

    async def body():
        while True:
            try:
                event = await asyncio.to_thread(channel.get, True, KEEPALIVE_SECONDS)
            except queue.Empty:
                yield ": keep-alive\n\n"
                continue
            if event is None:
                break
            yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _check_id(value: str) -> str:
    if not re.fullmatch(ID_PATTERN, value):
        raise HTTPException(status_code=400, detail="Invalid id")
    return value


def create_app(runtime_factory: Callable[[Settings], AgentRuntime] = create_runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = get_settings()
        configure_logging(settings.log_level)
        runtime = runtime_factory(settings)
        app.state.runtime = runtime
        app.state.runner = AgentRunner(runtime.graph, settings.analysis_concurrency)
        app.state.limiter = RateLimiter(settings.rate_limit_runs_per_minute)
        app.state.frame_ancestors = settings.frame_ancestors
        if runtime.problems:
            bar = "=" * 78
            log.warning(
                "\n%s\nBriefHound started WITHOUT API keys: the pages and samples work, but "
                "searches are disabled.\n%s\n%s\n%s",
                bar,
                "\n".join(f"  - {p}" for p in runtime.problems),
                SETUP_STEPS,
                bar,
            )
        log.info(
            "BriefHound %s ready: models=%s providers=%s",
            __version__,
            runtime.deps.router.model_names,
            runtime.deps.search.provider_names,
        )
        yield

    app = FastAPI(
        title="BriefHound API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # Framing is blocked unless FRAME_ANCESTORS names the sites allowed to embed the app.
        frame_ancestors = getattr(request.app.state, "frame_ancestors", "'none'")
        if frame_ancestors == "'none'":
            response.headers.setdefault("X-Frame-Options", "DENY")
        if not request.url.path.startswith("/api/docs"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; "
                f"connect-src 'self'; frame-ancestors {frame_ancestors}",
            )
        if not request.url.path.startswith("/api/"):
            # Pages and assets have no version in their URL, so browsers must revalidate them
            # (a cheap 304 via ETag / Last-Modified) instead of reusing a stale copy after a deploy.
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    def runner(request: Request) -> AgentRunner:
        return request.app.state.runner

    def require_keys(request: Request) -> None:
        problems = request.app.state.runtime.problems
        if problems:
            raise HTTPException(
                status_code=503,
                detail="BriefHound is running but has no API keys, so it cannot search. "
                + " ".join(problems)
                + " "
                + SETUP_STEPS,
            )

    @app.get("/api/health")
    def health(request: Request) -> dict[str, Any]:
        runtime = request.app.state.runtime
        return {
            "status": "ok",
            "version": __version__,
            "configured": not runtime.problems,
            "setup": {"missing": runtime.problems, "steps": SETUP_STEPS}
            if runtime.problems
            else None,
            "models": runtime.deps.router.model_names,
            "providers": runtime.deps.search.provider_names,
        }

    @app.get("/api/config")
    def public_config(request: Request) -> dict[str, Any]:
        s = request.app.state.runtime.settings
        return {
            "max_clarify_rounds": s.max_clarify_rounds,
            "min_relevant_postings": s.min_relevant_postings,
            "max_search_retries": s.max_search_retries,
            "analysis_batch_size": s.analysis_batch_size,
            "confidence": {
                "high_min": s.confidence_high_min,
                "medium_min": s.confidence_medium_min,
            },
        }

    @app.post("/api/runs")
    def start_run(body: StartRun, request: Request) -> StreamingResponse:
        require_keys(request)
        client = request.client.host if request.client else "unknown"
        if not request.app.state.limiter.allow(client):
            raise HTTPException(status_code=429, detail="Too many runs; please wait a minute.")
        _, events = runner(request).start(body.request, body.user_id, review_plan=body.review_plan)
        return _sse(events)

    @app.post("/api/runs/{thread_id}/resume")
    def resume_run(thread_id: str, body: ResumeRun, request: Request) -> StreamingResponse:
        _check_id(thread_id)
        require_keys(request)
        try:
            events = runner(request).resume(thread_id, body.answer, body.user_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _sse(events)

    @app.get("/api/runs")
    def list_runs(request: Request, user_id: str) -> list[dict[str, Any]]:
        """This user's recent runs, newest first (the history on /briefs)."""
        return runner(request).history(_check_id(user_id))

    @app.get("/api/runs/{thread_id}")
    def get_run(thread_id: str, request: Request, user_id: str = "anonymous") -> dict[str, Any]:
        snapshot = runner(request).snapshot(_check_id(thread_id), _check_id(user_id))
        if snapshot["status"] == "not_found":
            raise HTTPException(status_code=404, detail="Run not found")
        return snapshot

    def _complete(thread_id: str, request: Request) -> dict[str, Any]:
        snapshot = runner(request).snapshot(_check_id(thread_id))
        if snapshot["status"] != "complete":
            raise HTTPException(status_code=404, detail="Brief not available")
        return snapshot

    @app.get("/api/runs/{thread_id}/brief.json")
    def brief_json(thread_id: str, request: Request) -> JSONResponse:
        brief = _complete(thread_id, request)["brief"]
        return JSONResponse(
            brief,
            headers={
                "Content-Disposition": f'attachment; filename="briefhound-{thread_id[:8]}.json"'
            },
        )

    @app.get("/api/runs/{thread_id}/brief.md")
    def brief_md(thread_id: str, request: Request) -> PlainTextResponse:
        markdown = _complete(thread_id, request)["markdown"]
        return PlainTextResponse(
            markdown,
            media_type="text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="briefhound-{thread_id[:8]}.md"'
            },
        )

    @app.get("/api/preferences/{user_id}")
    def get_preferences(user_id: str, request: Request) -> dict[str, Any]:
        store = request.app.state.runtime.store
        item = store.get(_prefs_namespace(_check_id(user_id)), PREFERENCES_KEY)
        return item.value if item else {"defaults": {}, "recent_searches": []}

    @app.delete("/api/preferences/{user_id}", status_code=204)
    def forget_preferences(user_id: str, request: Request) -> None:
        request.app.state.runtime.store.delete(
            _prefs_namespace(_check_id(user_id)), PREFERENCES_KEY
        )

    @app.get("/api/samples")
    def list_samples() -> list[dict[str, Any]]:
        samples = []
        for folder in sorted(SAMPLES_DIR.glob("*/")) if SAMPLES_DIR.exists() else []:
            brief_path = folder / "brief.json"
            if not brief_path.exists():
                continue
            brief = json.loads(brief_path.read_text(encoding="utf-8"))
            samples.append(
                {
                    "name": folder.name,
                    "role": brief.get("role"),
                    "location": brief.get("location"),
                    "hiring_outlook": brief.get("hiring_outlook"),
                    "postings": brief.get("metrics", {}).get("relevant_postings"),
                }
            )
        return samples

    @app.get("/api/samples/{name}")
    def get_sample(name: str) -> dict[str, Any]:
        folder = SAMPLES_DIR / _check_id(name)
        if not (folder / "brief.json").exists():
            raise HTTPException(status_code=404, detail="Sample not found")
        interaction = folder / "interaction.json"
        return {
            "brief": json.loads((folder / "brief.json").read_text(encoding="utf-8")),
            "markdown": (folder / "brief.md").read_text(encoding="utf-8"),
            "interaction": json.loads(interaction.read_text(encoding="utf-8"))
            if interaction.exists()
            else None,
        }

    @app.get("/api/graph", response_class=PlainTextResponse)
    def graph_mermaid(request: Request) -> str:
        return request.app.state.runtime.graph.get_graph().draw_mermaid()

    if FRONTEND_DIR.exists():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIR / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "index.html")

        @app.get("/app", include_in_schema=False)
        def workspace_page() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "app.html")

        @app.get("/briefs", include_in_schema=False)
        def briefs_page() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "briefs.html")

    return app


app = create_app()
