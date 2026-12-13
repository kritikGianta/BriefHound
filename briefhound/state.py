"""Graph state.

Counters are derived rather than stored: clarify rounds = len(clarifications), search retries =
len(search_attempts) - 1. One source of truth means routing can never disagree with the history
shown in the run notes.
"""

import inspect
import operator
from typing import Annotated, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel

from briefhound import schemas
from briefhound.schemas import (
    BatchResult,
    ClarificationRound,
    HiringRequest,
    MarketBrief,
    MarketMetrics,
    PlanReview,
    Posting,
    PostingIndex,
    RunEvent,
    SearchAttempt,
    SearchPlan,
    SkillCount,
)


class AgentState(TypedDict, total=False):
    # Input
    request_text: str  # the hiring request exactly as the user typed it
    preferences: dict[str, str]  # long-term preferences loaded from the Store (e.g. currency)
    review_plan: bool  # opt-in: pause once so the user can approve or edit the first search plan

    # Intake and human-in-the-loop clarification
    request: HiringRequest | None  # structured fields parsed from request_text + answers
    is_clear: bool  # routing flag: skip or enter the clarify pause
    pending_questions: list[str]  # 1-3 questions shown at the next pause
    clarifications: Annotated[list[ClarificationRound], operator.add]  # Q&A history
    assumptions: list[str]  # defaults chosen at the latest intake (replaced, not appended)

    # Search
    search_plan: SearchPlan | None  # current plan; replaced when broadening
    plan_review: PlanReview | None  # outcome of the plan-approval pause, if it happened
    search_attempts: Annotated[list[SearchAttempt], operator.add]  # one entry per fetch round
    search_exhausted: bool  # set by plan when a retry would only repeat an earlier search
    postings: list[Posting]  # every unique posting fetched so far; relevance applied on read

    # Analysis
    metrics: MarketMetrics | None  # deterministic demand and pay statistics
    batch_results: Annotated[list[BatchResult], operator.add]  # fan-in from parallel batches
    skills: list[SkillCount]  # merged skill frequencies, counted once per posting
    skill_coverage: int  # postings whose text mentions at least one skill (share denominator)
    posting_index: PostingIndex | None  # which postings each figure counts (insight -> postings)

    # Output
    brief: MarketBrief | None
    brief_markdown: str | None

    # Observability
    run_log: Annotated[list[RunEvent], operator.add]  # timeline shown in the UI and run notes


class BatchInput(TypedDict):
    """Payload sent to each parallel analyze_batch node via the Send API."""

    batch_index: int
    postings: list[Posting]
    role: str


def clarify_rounds(state: AgentState) -> int:
    return len(state.get("clarifications") or [])


def search_retries(state: AgentState) -> int:
    return max(0, len(state.get("search_attempts") or []) - 1)


def checkpoint_serde() -> JsonPlusSerializer:
    """Serializer that explicitly allow-lists our Pydantic models for checkpoint round-trips."""
    allowed = [
        (obj.__module__, obj.__name__)
        for _, obj in inspect.getmembers(schemas, inspect.isclass)
        if issubclass(obj, BaseModel) and obj.__module__ == schemas.__name__
    ]
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)
