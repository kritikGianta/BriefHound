"""Builds the production graph: real providers, SQLite cache, checkpointer and long-term store."""

import sqlite3
from dataclasses import dataclass, field

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.sqlite import SqliteStore

from briefhound.config import Settings, get_settings
from briefhound.graph import build_graph
from briefhound.jobs.cache import ResponseCache
from briefhound.jobs.fx import FxRates
from briefhound.jobs.providers import AdzunaProvider, JobProvider, JoobleProvider
from briefhound.jobs.service import JobSearchService
from briefhound.llm import LLMUnavailableError, build_router
from briefhound.nodes import AgentDeps
from briefhound.state import checkpoint_serde


def build_providers(settings: Settings) -> list[JobProvider]:
    timeout = settings.http_timeout_seconds
    available: dict[str, JobProvider] = {
        "adzuna": AdzunaProvider(
            settings.adzuna_app_id,
            settings.adzuna_app_key.get_secret_value() if settings.adzuna_app_key else None,
            timeout=timeout,
        ),
        "jooble": JoobleProvider(
            settings.jooble_api_key.get_secret_value() if settings.jooble_api_key else None,
            timeout=timeout,
        ),
    }
    return [available[name] for name in settings.jobs_providers]


def build_deps(settings: Settings) -> AgentDeps:
    cache = ResponseCache(settings.cache_db_path, ttl_seconds=settings.cache_ttl_hours * 3600)
    providers = build_providers(settings)
    if not any(p.available() for p in providers):
        raise RuntimeError(
            "No job data provider configured. Set ADZUNA_* or JOOBLE_API_KEY in .env."
        )
    return AgentDeps(
        settings=settings,
        router=build_router(settings),
        search=JobSearchService(providers, cache),
        fx=FxRates(cache, live=settings.live_fx_rates),
    )


class NoModelRouter:
    """Stands in for the model router when no key is configured. Runs are refused before they
    reach the graph, so this only keeps the app (pages, samples, history) able to start."""

    model_names: list[str] = []

    def structured(self, *_args, **_kwargs):
        raise LLMUnavailableError(["no model API key configured"])

    def with_tools(self, *_args, **_kwargs):
        raise LLMUnavailableError(["no model API key configured"])


@dataclass
class AgentRuntime:
    settings: Settings
    deps: AgentDeps
    graph: CompiledStateGraph
    store: SqliteStore
    # Missing keys. When set, the web app serves pages, samples and history but refuses runs.
    problems: list[str] = field(default_factory=list)


def _connect(path, *, autocommit: bool = False) -> sqlite3.Connection:
    """SQLite connection safe to share between the web server and CLI processes.

    WAL lets readers and a writer work concurrently, and the busy timeout waits for a lock
    instead of failing. SqliteStore manages its own BEGIN/COMMIT, so it needs autocommit mode;
    otherwise its setup() leaves an implicit transaction open and locks the file.
    """
    conn = sqlite3.connect(
        path,
        check_same_thread=False,
        timeout=30,
        isolation_level=None if autocommit else "",
    )
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def create_runtime(settings: Settings | None = None) -> AgentRuntime:
    settings = settings or get_settings()
    settings.ensure_data_dir()
    problems = settings.missing_keys()
    if problems:
        cache = ResponseCache(settings.cache_db_path, ttl_seconds=settings.cache_ttl_hours * 3600)
        deps = AgentDeps(
            settings=settings,
            router=NoModelRouter(),
            search=JobSearchService(build_providers(settings), cache),
            fx=FxRates(cache, live=settings.live_fx_rates),
        )
    else:
        deps = build_deps(settings)
    checkpointer = SqliteSaver(_connect(settings.checkpoint_db_path), serde=checkpoint_serde())
    store = SqliteStore(_connect(settings.store_db_path, autocommit=True))
    store.setup()
    graph = build_graph(deps, checkpointer=checkpointer, store=store)
    return AgentRuntime(settings=settings, deps=deps, graph=graph, store=store, problems=problems)
