"""Test doubles: a scripted LLM router and a programmable job provider. They plug into the real
graph, service and cache code, so tests exercise everything except the network."""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

from briefhound.jobs.http import ProviderError
from briefhound.jobs.providers import SearchQuery
from briefhound.llm import LLMResult, LLMUnavailableError
from briefhound.schemas import (
    BriefDraft,
    HiringRequest,
    InsightDraft,
    IntakeAssessment,
    Posting,
    PostingSkills,
    SearchPlan,
    SkillExtraction,
)


def make_posting(
    i: int,
    title: str = "Data Analyst",
    *,
    company: str | None = None,
    description: str = "SQL and Excel reporting",
    salary: tuple | None = None,
    period: str | None = None,
    estimate: bool = False,
    currency: str = "INR",
    days_old: int = 3,
    source: str = "adzuna",
) -> Posting:
    low, high = salary if salary else (None, None)
    return Posting(
        id=f"{source}:{i}",
        source=source,
        title=title,
        company=company or f"Company {i}",
        location="Bangalore",
        description=description,
        url=f"https://example.com/{i}",
        created=datetime.now(UTC) - timedelta(days=days_old),
        salary_min=low,
        salary_max=high,
        salary_currency=currency if salary else None,
        salary_period=period,
        salary_is_estimate=estimate,
    )


class FakeProvider:
    """Serves postings from a function of (query, page); can raise scripted errors."""

    def __init__(
        self,
        name: str = "adzuna",
        postings_for: Callable | None = None,
        errors: list[ProviderError] | None = None,
        page_size: int = 50,
        countries: set[str] | None = None,
    ):
        self.name = name
        self.page_size = page_size
        self.postings_for = postings_for or (lambda query, page: [])
        self.errors = list(errors or [])
        self.countries = countries
        self.calls: list[tuple[SearchQuery, int]] = []

    def available(self) -> bool:
        return True

    def supports(self, country: str) -> bool:
        return self.countries is None or country in self.countries

    def cache_params(self, query: SearchQuery, page: int) -> dict[str, Any]:
        return {
            "q": query.title,
            "l": query.location,
            "c": query.country,
            "d": query.max_days_old,
            "p": page,
        }

    def fetch_page(self, query: SearchQuery, page: int) -> Any:
        self.calls.append((query, page))
        if self.errors:
            raise self.errors.pop(0)
        postings = self.postings_for(query, page)
        return {"items": [p.model_dump(mode="json") for p in postings], "total": len(postings)}

    def parse(self, raw: Any, query: SearchQuery) -> tuple[list[Posting], int | None]:
        return [Posting.model_validate(item) for item in raw["items"]], raw["total"]


def _human(messages: list[BaseMessage]) -> str:
    return messages[-1].content if messages else ""


def default_intake(messages: list[BaseMessage]) -> IntakeAssessment:
    text = " ".join(m.content for m in messages)
    request = re.search(r"Hiring request: (.*)", text).group(1)
    answers = re.findall(r"answer: (.*)", text)
    role, _, location = (p.strip() for p in request.partition(","))
    if answers and "austin" in answers[-1].lower():
        return IntakeAssessment(
            request=HiringRequest(
                role="Software Engineer", location="Austin, TX", country_code="us"
            ),
            is_clear=True,
        )
    if role.lower() == "engineer":
        return IntakeAssessment(
            request=HiringRequest(role="Engineer", location=location, country_code="us"),
            is_clear=False,
            ambiguities=["engineering discipline", "state or city"],
            questions=["Which kind of engineer?", "Whole state or a city?"],
        )
    currency = "EUR" if "eur" in request.lower() else None
    code = "in" if "bangalore" in location.lower() else "us"
    return IntakeAssessment(
        request=HiringRequest(
            role=role,
            location=location.replace(" in EUR", ""),
            country_code=code,
            currency=currency,
        ),
        is_clear=True,
    )


def default_plan(messages: list[BaseMessage]) -> SearchPlan:
    request = json.loads(re.search(r"Request: (\{.*\})", _human(messages)).group(1))
    return SearchPlan(
        title_variants=[request["role"]],
        location=request.get("location", ""),
        country_code=request.get("country_code", "us"),
        max_days_old=30,
        target_postings=100,
        rationale="test plan",
    )


def default_skills(messages: list[BaseMessage]) -> SkillExtraction:
    entries = []
    for line in _human(messages).splitlines():
        if line.startswith("{"):
            row = json.loads(line)
            skills = [
                word
                for word in ("SQL", "Postgres", "Python", "Excel", "Tableau")
                if word.lower() in row["text"].lower()
            ]
            entries.append(PostingSkills(posting_id=row["id"], skills=skills))
    return SkillExtraction(postings=entries)


def default_brief(messages: list[BaseMessage]) -> BriefDraft:
    rows = re.findall(r"^- ([a-z0-9_.]+): (.*) \(based on \d+ postings\)$", _human(messages), re.M)
    insights = [
        InsightDraft(
            dimension=_dimension(key),
            finding=value[0].upper() + value[1:] + ".",
            evidence_keys=[key],
        )
        for key, value in rows[:5]
    ]
    return BriefDraft(
        summary="The market is active.",
        insights=insights,
        recommended_title="Data Analyst",
        title_rationale="Most common title.",
        lead_skills=["SQL", "Excel"],
        hiring_outlook="Competitive",
        outlook_reason="Many employers are hiring.",
    )


def _dimension(key: str) -> str:
    prefix = key.split(".")[0]
    return {"pay": "compensation", "skill": "skills"}.get(prefix, prefix)


def tool_calls_from_plan(messages: list[BaseMessage]) -> AIMessage:
    plan = json.loads(re.search(r"Search plan: (\{.*\})", _human(messages)).group(1))
    calls = [
        {
            "name": "search_jobs",
            "id": f"call-{i}",
            "args": {
                "title": title,
                "location": plan["location"],
                "country": plan["country_code"],
                "max_days_old": plan["max_days_old"],
                "max_results": 200,
            },
        }
        for i, title in enumerate(plan["title_variants"])
    ]
    return AIMessage(content="", tool_calls=calls)


class FakeRouter:
    """Routes structured() by schema to handler functions; a handler may raise LLMUnavailableError
    to simulate every model failing."""

    model_names = ["fake:model"]

    def __init__(self, **overrides: Callable):
        self.handlers: dict[type, Callable] = {
            IntakeAssessment: default_intake,
            SearchPlan: default_plan,
            SkillExtraction: default_skills,
            BriefDraft: default_brief,
        }
        self.tools_handler: Callable = overrides.pop("tools", tool_calls_from_plan)
        for name, handler in overrides.items():
            schema = {
                "intake": IntakeAssessment,
                "plan": SearchPlan,
                "skills": SkillExtraction,
                "brief": BriefDraft,
            }[name]
            self.handlers[schema] = handler
        self.calls: list[str] = []

    def structured(self, schema, messages, validate=None) -> LLMResult:
        self.calls.append(schema.__name__)
        value = self.handlers[schema](messages)
        if validate:
            validate(value)
        return LLMResult(value=value, model="fake:model")

    def with_tools(self, tools, messages) -> LLMResult:
        self.calls.append("tools")
        return LLMResult(value=self.tools_handler(messages), model="fake:model")


def unavailable(*_args, **_kwargs):
    raise LLMUnavailableError(["fake: 503 UNAVAILABLE"])
