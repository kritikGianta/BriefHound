import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from briefhound.config import Settings
from briefhound.graph import build_graph
from briefhound.jobs.fx import FxRates
from briefhound.jobs.service import JobSearchService
from briefhound.nodes import AgentDeps
from tests.fakes import FakeProvider, FakeRouter


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path, google_api_key=None, groq_api_key=None)


@pytest.fixture
def fx() -> FxRates:
    return FxRates(live=False)


@pytest.fixture
def make_graph(settings, fx):
    """Factory: build a compiled graph around fake LLM and provider(s)."""

    def factory(router=None, providers=None, checkpointer=None, store=None, **setting_overrides):
        cfg = settings.model_copy(update=setting_overrides)
        deps = AgentDeps(
            settings=cfg,
            router=router or FakeRouter(),
            search=JobSearchService(providers or [FakeProvider()], cache=None),
            fx=fx,
        )
        graph = build_graph(
            deps,
            checkpointer=checkpointer or InMemorySaver(),
            store=store if store is not None else InMemoryStore(),
        )
        return graph, deps

    return factory


def run_config(thread_id: str = "t1", user_id: str = "u1") -> dict:
    return {"configurable": {"thread_id": thread_id, "user_id": user_id}, "recursion_limit": 60}
