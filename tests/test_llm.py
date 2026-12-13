import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from briefhound.llm import LLMRouter, LLMUnavailableError, NamedModel


class Answer(BaseModel):
    value: int


class StubModel:
    """Minimal stand-in for a chat model: each call pops the next scripted response."""

    def __init__(self, responses: list):
        self.responses = list(responses)
        self.calls: list[list] = []
        self.structured_kwargs: list[dict] = []

    def _next(self, messages):
        self.calls.append(list(messages))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def with_structured_output(self, schema, **kwargs):
        self.structured_kwargs.append(kwargs)
        return RunnableLambda(self._next)

    def bind_tools(self, tools):
        return RunnableLambda(self._next)


def router(*models: StubModel, attempts: int = 2) -> LLMRouter:
    named = [NamedModel(f"m{i}", m) for i, m in enumerate(models)]
    return LLMRouter(named, attempts_per_model=attempts, sleep=lambda _s: None)


MSG = [HumanMessage("q")]


def test_first_model_success():
    m = StubModel([Answer(value=1)])
    result = router(m).structured(Answer, MSG)
    assert result.value == Answer(value=1)
    assert result.model == "m0"
    assert result.failures == []


def test_dict_output_is_validated():
    result = router(StubModel([{"value": 3}])).structured(Answer, MSG)
    assert result.value.value == 3


def test_malformed_output_retried_with_repair_hint():
    m = StubModel([None, {"value": "not-int"}, Answer(value=2)])
    result = router(m, attempts=3).structured(Answer, MSG)
    assert result.value.value == 2
    assert len(result.failures) == 2
    assert "could not be used" in m.calls[1][-1].content


def test_rate_limit_skips_to_next_model_without_retry():
    primary = StubModel([RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"), Answer(value=9)])
    fallback = StubModel([Answer(value=5)])
    result = router(primary, fallback).structured(Answer, MSG)
    assert result.model == "m1"
    assert len(primary.calls) == 1


@pytest.mark.parametrize(
    "error", ["503 UNAVAILABLE high demand", "401 invalid api key", "404 model_not_found"]
)
def test_capacity_auth_and_missing_model_errors_fall_back(error):
    primary = StubModel([RuntimeError(error)])
    result = router(primary, StubModel([Answer(value=1)])).structured(Answer, MSG)
    assert result.model == "m1"


def test_all_models_failing_raises_with_history():
    r = router(StubModel([None, None]), StubModel([RuntimeError("429")]))
    with pytest.raises(LLMUnavailableError) as info:
        r.structured(Answer, MSG)
    assert len(info.value.failures) == 3


def test_semantic_validator_forces_retry():
    def must_be_positive(a: Answer) -> None:
        if a.value <= 0:
            raise ValueError("value must be positive")

    m = StubModel([Answer(value=-1), Answer(value=4)])
    result = router(m).structured(Answer, MSG, validate=must_be_positive)
    assert result.value.value == 4
    assert "value must be positive" in result.failures[0]


def test_with_tools_requires_a_tool_call():
    no_call = AIMessage(content="I would search for jobs")
    call = AIMessage(content="", tool_calls=[{"name": "search_jobs", "args": {}, "id": "1"}])
    m = StubModel([no_call, call])
    result = router(m).with_tools([], MSG)
    assert result.value.tool_calls[0]["name"] == "search_jobs"
    assert "calling one of the available tools" in m.calls[1][-1].content


def test_structured_method_is_passed_per_model():
    default, groq = StubModel([None]), StubModel([Answer(value=1)])
    r = LLMRouter(
        [NamedModel("a", default), NamedModel("b", groq, structured_method="json_schema")],
        attempts_per_model=1,
        sleep=lambda _s: None,
    )
    assert r.structured(Answer, MSG).model == "b"
    assert default.structured_kwargs == [{}]
    assert groq.structured_kwargs == [{"method": "json_schema"}]


def test_router_requires_models():
    with pytest.raises(ValueError):
        LLMRouter([])
