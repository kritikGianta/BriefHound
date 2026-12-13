"""LLM access with an explicit fallback chain.

Each call walks the configured models in order. Malformed or invalid output is retried on the same
model with a repair hint; capacity and auth errors (429, 503, 401/403) skip straight to the next
model since retrying them immediately only burns quota. The model that answered is returned so it
can be recorded in the brief's run notes.
"""

import logging
import time
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel, ValidationError

from briefhound.config import Settings

log = logging.getLogger(__name__)

warnings.filterwarnings("ignore", message=".*uses fixed sampling defaults.*")

T = TypeVar("T", bound=BaseModel)

_CAPACITY_MARKERS = (
    "429",
    "resource_exhausted",
    "ratelimit",
    "rate limit",
    "quota",
    "503",
    "unavailable",
    "overloaded",
    "high demand",
    "504",
    "deadline_exceeded",
    "timed out",
    "timeout",
)
_AUTH_MARKERS = (
    "401",
    "403",
    "permission_denied",
    "unauthenticated",
    "invalid api key",
    "api key not valid",
    "api_key_invalid",
)
_NOT_FOUND_MARKERS = ("404", "not_found", "model_not_found", "does not exist")

_REPAIR_HINT = (
    "Your previous answer could not be used: {error}\n"
    "Answer again, following the requested schema exactly."
)
_TOOL_HINT = "You must respond by calling one of the available tools."


class LLMUnavailableError(RuntimeError):
    def __init__(self, failures: list[str]):
        self.failures = failures
        super().__init__("All configured LLMs failed: " + " | ".join(failures[-4:]))


@dataclass(frozen=True)
class NamedModel:
    name: str
    model: BaseChatModel
    # None uses the provider default; Groq's gpt-oss is reliable only with native json_schema.
    structured_method: str | None = None


@dataclass
class LLMResult(Generic[T]):
    value: Any
    model: str
    failures: list[str] = field(default_factory=list)


def _short(exc: BaseException, limit: int = 220) -> str:
    if isinstance(exc, ValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        text = f"schema validation failed at {first.get('loc')}: {first.get('msg')}"
    else:
        text = f"{type(exc).__name__}: {exc}"
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _matches(exc: BaseException, markers: Sequence[str]) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(m in text for m in markers)


def _skip_model(exc: BaseException) -> bool:
    # Validation errors echo model output, which could contain any marker text.
    if isinstance(exc, ValidationError):
        return False
    return (
        _matches(exc, _CAPACITY_MARKERS)
        or _matches(exc, _AUTH_MARKERS)
        or _matches(exc, _NOT_FOUND_MARKERS)
    )


def build_chat_model(spec: str, settings: Settings) -> BaseChatModel | None:
    provider, _, name = spec.partition(":")
    if provider == "google" and settings.google_api_key:
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=name,
            api_key=settings.google_api_key.get_secret_value(),
            temperature=0,
            timeout=settings.llm_timeout_seconds,
            max_retries=1,
        )
    if provider == "groq" and settings.groq_api_key:
        from langchain_groq import ChatGroq

        return ChatGroq(
            model=name,
            api_key=settings.groq_api_key.get_secret_value(),
            temperature=0,
            timeout=settings.llm_timeout_seconds,
            max_retries=1,
        )
    return None


class LLMRouter:
    def __init__(
        self,
        models: Sequence[NamedModel],
        attempts_per_model: int = 2,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not models:
            raise ValueError("LLMRouter needs at least one model")
        self.models = list(models)
        self.attempts = attempts_per_model
        self._sleep = sleep

    @property
    def model_names(self) -> list[str]:
        return [m.name for m in self.models]

    def structured(
        self,
        schema: type[T],
        messages: Sequence[BaseMessage],
        validate: Callable[[T], None] | None = None,
    ) -> LLMResult[T]:
        """Return a validated instance of schema. validate may raise ValueError to force a retry."""

        def run(named: NamedModel, convo: list[BaseMessage]) -> T:
            kwargs = {"method": named.structured_method} if named.structured_method else {}
            raw = named.model.with_structured_output(schema, **kwargs).invoke(convo)
            value = raw if isinstance(raw, schema) else schema.model_validate(raw)
            if validate:
                validate(value)
            return value

        return self._walk(run, messages, lambda exc: _REPAIR_HINT.format(error=_short(exc)))

    def with_tools(
        self, tools: Sequence[Any], messages: Sequence[BaseMessage]
    ) -> LLMResult[AIMessage]:
        """Return an AIMessage that contains at least one tool call."""

        def run(named: NamedModel, convo: list[BaseMessage]) -> AIMessage:
            message = named.model.bind_tools(list(tools)).invoke(convo)
            if not getattr(message, "tool_calls", None):
                raise ValueError("model answered without calling a tool")
            return message

        return self._walk(run, messages, lambda _exc: _TOOL_HINT)

    def _walk(
        self,
        run: Callable[[NamedModel, list[BaseMessage]], Any],
        messages: Sequence[BaseMessage],
        hint: Callable[[BaseException], str],
    ) -> LLMResult:
        failures: list[str] = []
        for named in self.models:
            convo = list(messages)
            for attempt in range(1, self.attempts + 1):
                try:
                    value = run(named, convo)
                    if failures:
                        log.info(
                            "LLM call succeeded on %s after %d failure(s)",
                            named.name,
                            len(failures),
                        )
                    return LLMResult(value=value, model=named.name, failures=failures)
                except Exception as exc:  # noqa: BLE001 - every provider raises its own types
                    note = f"{named.name} attempt {attempt}: {_short(exc)}"
                    failures.append(note)
                    log.warning(note)
                    if _skip_model(exc):
                        break
                    convo = [*messages, HumanMessage(hint(exc))]
                    if attempt < self.attempts:
                        self._sleep(0.5 * attempt)
        raise LLMUnavailableError(failures)


def build_named_model(spec: str, settings: Settings) -> NamedModel | None:
    model = build_chat_model(spec, settings)
    if model is None:
        return None
    method = "json_schema" if spec.startswith("groq:") else None
    return NamedModel(spec, model, structured_method=method)


def build_router(settings: Settings) -> LLMRouter:
    models = []
    for spec in settings.llm_models:
        named = build_named_model(spec, settings)
        if named is None:
            log.warning("Skipping %s: no API key configured for its provider", spec)
            continue
        models.append(named)
    if not models:
        raise RuntimeError(
            "No usable LLM configured. Set GOOGLE_API_KEY and/or GROQ_API_KEY in .env."
        )
    return LLMRouter(models, attempts_per_model=settings.llm_attempts_per_model)
