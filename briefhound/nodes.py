"""LangGraph nodes and routing functions.

Every node degrades instead of crashing: if all LLMs fail, intake falls back to a comma split,
planning to a direct plan, fetching to executing the plan without the model, skill extraction to
keyword matching and the brief to a rule-based template. Each fallback is written to the run log
so it shows up in the brief's run notes.
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from langgraph.types import Send, interrupt
from pydantic import ValidationError

from briefhound import briefing
from briefhound.analytics import (
    compute_market_metrics,
    dedupe,
    excluded_term,
    filter_relevant,
    index_postings,
    is_relevant,
    title_tokens,
)
from briefhound.config import Settings
from briefhound.jobs.countries import country_name, currency_for, to_country_code
from briefhound.jobs.fx import FxRates
from briefhound.jobs.service import CallBudget, JobSearchService, SearchOutcome
from briefhound.jobs.tools import make_search_tool
from briefhound.llm import LLMRouter, LLMUnavailableError
from briefhound.prompts import (
    brief_messages,
    fetch_messages,
    intake_messages,
    plan_messages,
    skills_messages,
)
from briefhound.report import render_markdown
from briefhound.schemas import (
    BatchResult,
    BriefDraft,
    ClarificationRound,
    HiringRequest,
    IntakeAssessment,
    PlanReview,
    Posting,
    PostingIndex,
    RunEvent,
    RunNotes,
    SearchAttempt,
    SearchPlan,
    SkillExtraction,
)
from briefhound.skills import count_skills, keyword_skills, normalise_skills
from briefhound.state import AgentState, BatchInput, clarify_rounds, search_retries

log = logging.getLogger(__name__)

PREFERENCES_KEY = "profile"
VAGUE_ANSWERS = {
    "",
    "any",
    "anything",
    "whatever",
    "not sure",
    "dont know",
    "don't know",
    "idk",
    "no preference",
    "skip",
    "n/a",
    "na",
    "none",
}


@dataclass
class AgentDeps:
    settings: Settings
    router: LLMRouter
    search: JobSearchService
    fx: FxRates


def _event(node: str, message: str, level: str = "info", model: str | None = None) -> RunEvent:
    return RunEvent(node=node, message=message, level=level, model=model)


def _user_id(config: RunnableConfig) -> str:
    return str((config.get("configurable") or {}).get("user_id") or "anonymous")


def _prefs_namespace(user_id: str) -> tuple[str, ...]:
    return ("users", user_id, "preferences")


def _question_text(question: str) -> str:
    """'Which city? [Austin, Dallas]' -> 'Which city?' (the bracketed options are UI hints)."""
    return re.sub(r"\s*\[[^\]]*\]\s*$", "", question).strip() or question


def normalise_answer(answer: object, questions: list[str]) -> str:
    """Accept a plain string, a list aligned with the questions, or a {question: answer} dict."""
    questions = [_question_text(q) for q in questions]
    if isinstance(answer, dict):
        parts = [f"{q} -> {str(a).strip()}" for q, a in answer.items() if str(a).strip()]
        text = "; ".join(parts)
    elif isinstance(answer, list | tuple):
        parts = [
            f"{q} -> {str(a).strip()}"
            for q, a in zip(questions, answer, strict=False)
            if str(a).strip()
        ]
        text = "; ".join(parts)
    else:
        text = str(answer or "").strip()
    return text[:1000] or "No preference"


APPROVALS = {"", "approve", "approved", "yes", "y", "ok", "okay", "looks good", "go", "run it"}
PLAN_EDIT_FIELDS = ("title_variants", "location", "max_days_old", "exclude_terms")


def _titles(value: object) -> list[str]:
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    if isinstance(value, list | tuple):
        return [str(t).strip() for t in value if str(t).strip()]
    return []


def apply_plan_review(plan: SearchPlan, answer: object) -> tuple[SearchPlan, PlanReview]:
    """Turn the user's reply at the plan pause into the plan to run.

    Accepts True / None / an approval word, {"approve": true}, edited fields as a dict
    ({"title_variants": [...], "location": "...", "max_days_old": 14}), a list of titles, or a
    comma-separated string of titles. Edits go through SearchPlan's own validators (dedupe,
    clamping); edits that fail validation leave the proposed plan unchanged.
    """
    if answer is None or answer is True:
        return plan, PlanReview(approved_as_proposed=True)
    if isinstance(answer, str) and answer.casefold().strip(" .!") in APPROVALS:
        return plan, PlanReview(approved_as_proposed=True)
    if isinstance(answer, dict):
        edits = {k: answer[k] for k in PLAN_EDIT_FIELDS if k in answer}
    else:
        edits = {"title_variants": answer}
    if "title_variants" in edits:
        edits["title_variants"] = _titles(edits["title_variants"])
    try:
        edited = SearchPlan.model_validate({**plan.model_dump(), **edits})
    except ValidationError as exc:
        problem = exc.errors()[0].get("msg", "invalid value") if exc.errors() else "invalid value"
        return plan, PlanReview(
            approved_as_proposed=True,
            note=f"Requested edits were not valid ({problem}); ran the proposed plan.",
        )
    changes = []
    if edited.title_variants != plan.title_variants:
        changes.append(
            f"Titles: {', '.join(plan.title_variants)} -> {', '.join(edited.title_variants)}"
        )
    if edited.location != plan.location:
        old, new = plan.location or "whole country", edited.location or "whole country"
        changes.append(f"Location: {old} -> {new}")
    if edited.max_days_old != plan.max_days_old:
        changes.append(f"Posted within: {plan.max_days_old} -> {edited.max_days_old} days")
    if edited.exclude_terms != plan.exclude_terms:
        old = ", ".join(plan.exclude_terms) or "none"
        changes.append(
            f"Left out titles with: {old} -> {', '.join(edited.exclude_terms) or 'none'}"
        )
    if not changes:
        return plan, PlanReview(approved_as_proposed=True)
    return edited, PlanReview(approved_as_proposed=False, changes=changes)


def heuristic_intake(request_text: str, rounds: list[ClarificationRound]) -> IntakeAssessment:
    """Used only when no LLM is reachable: 'Role, Location' split on the first comma."""
    combined = request_text
    if rounds:
        combined = rounds[-1].answer if "," in rounds[-1].answer else request_text
    role, _, location = (part.strip() for part in combined.partition(","))
    request = HiringRequest(
        role=role or None, location=location or None, country_code=to_country_code(location)
    )
    clear = bool(request.role and request.location and len(request.role.split()) >= 2)
    return IntakeAssessment(
        request=request,
        is_clear=clear,
        questions=[] if clear else default_questions(request),
        assumptions=["Request parsed with a simple rule because no language model was available."],
    )


def default_questions(request: HiringRequest) -> list[str]:
    questions = []
    if not request.role or len(request.role.split()) < 2:
        questions.append(
            "Which specific role do you mean? (e.g. software engineer, civil "
            "engineer, data analyst)"
        )
    if not request.location:
        questions.append(
            "Where is the role based? (a city such as Austin, or a whole region or country)"
        )
    return questions or ["Could you describe the role and location more specifically?"]


def ensure_broader(new: SearchPlan, previous: SearchPlan, attempt: int) -> SearchPlan:
    """Guarantee each retry is actually wider than the last, whatever the model proposed."""
    titles = [previous.title_variants[0]]
    titles += [t for t in new.title_variants if t.casefold() not in {x.casefold() for x in titles}]
    titles += [
        t for t in previous.title_variants if t.casefold() not in {x.casefold() for x in titles}
    ]
    return new.model_copy(
        update={
            "title_variants": titles[:5],
            "max_days_old": max(new.max_days_old, min(90, previous.max_days_old * 2)),
            "location": "" if attempt >= 2 else new.location,
            "target_postings": max(new.target_postings, previous.target_postings),
            # A wider search must not let back in the jobs the first plan ruled out.
            "exclude_terms": list(dict.fromkeys([*previous.exclude_terms, *new.exclude_terms]))[:8],
        }
    )


def covered_by(plan: SearchPlan, earlier: SearchPlan) -> bool:
    """True when an earlier search already asked the job boards for everything this plan would:
    the same or fewer titles, in the same place (or the whole country), over no longer a window."""
    same_titles = {t.casefold() for t in plan.title_variants} <= {
        t.casefold() for t in earlier.title_variants
    }
    same_place = plan.country_code == earlier.country_code and (
        not earlier.location or plan.location.casefold() == earlier.location.casefold()
    )
    return same_titles and same_place and plan.max_days_old <= earlier.max_days_old


def search_variants(state: AgentState) -> list[str]:
    variants = [a.plan.title_variants for a in state.get("search_attempts") or []]
    flat = [t for group in variants for t in group]
    request = state.get("request")
    if request and request.role:
        flat.insert(0, request.role)
    return flat


def search_exclusions(state: AgentState) -> list[str]:
    """The current plan's exclusions, minus two kinds of mistake: terms that share a word with
    the role or a searched title ('nurse' in a nurse search would throw away every posting), and
    terms made only of seniority or contract words ('principal', 'senior', 'intern'), which
    change the level of a job, not the job."""
    plan = state.get("search_plan")
    if not plan or not plan.exclude_terms:
        return []
    own: set[str] = set()
    for variant in search_variants(state):
        own |= title_tokens(variant)
    return [t for t in plan.exclude_terms if title_tokens(t) and not title_tokens(t) & own]


def relevant_postings(state: AgentState, limit: int | None = None) -> list[Posting]:
    relevant = filter_relevant(
        state.get("postings") or [], search_variants(state), search_exclusions(state)
    )
    return relevant[:limit] if limit else relevant


def left_out(count: int) -> str:
    if count == 1:
        return "Left out 1 posting whose title names a different job"
    return f"Left out {count} postings whose titles name a different job"


def excluded_postings(state: AgentState) -> tuple[list[Posting], list[str]]:
    """Postings whose title matched a searched title but named a different job, and the
    exclusions that removed them (for the run log and the brief's caveats)."""
    terms = search_exclusions(state)
    if not terms:
        return [], []
    variants = search_variants(state)
    dropped, used = [], []
    for posting in state.get("postings") or []:
        term = excluded_term(posting.title, terms)
        if term and is_relevant(posting.title, variants):
            dropped.append(posting)
            used.append(term)
    return dropped, list(dict.fromkeys(used))


class AgentNodes:
    def __init__(self, deps: AgentDeps):
        self.deps = deps
        self.settings = deps.settings
        self.router = deps.router

    # --- Memory --------------------------------------------------------------------------------

    def recall(self, state: AgentState, config: RunnableConfig, runtime: Runtime) -> AgentState:
        prefs: dict[str, str] = {}
        if runtime.store is not None:
            item = runtime.store.get(_prefs_namespace(_user_id(config)), PREFERENCES_KEY)
            if item:
                prefs = {k: str(v) for k, v in (item.value.get("defaults") or {}).items()}
        message = (
            "Loaded saved preferences: " + ", ".join(f"{k}={v}" for k, v in prefs.items())
            if prefs
            else "No saved preferences for this user yet"
        )
        return {"preferences": prefs, "run_log": [_event("recall", message)]}

    def remember(self, state: AgentState, config: RunnableConfig, runtime: Runtime) -> AgentState:
        request = state.get("request")
        if runtime.store is None or request is None:
            return {}
        namespace = _prefs_namespace(_user_id(config))
        item = runtime.store.get(namespace, PREFERENCES_KEY)
        value = dict(item.value) if item else {}
        defaults = dict(value.get("defaults") or {})
        if request.currency:
            defaults["currency"] = request.currency
        if request.work_mode:
            defaults["work_mode"] = request.work_mode
        if request.country_code:
            defaults["country_code"] = request.country_code
        recent = [r for r in value.get("recent_searches", []) if r != request.label()]
        value.update({"defaults": defaults, "recent_searches": [request.label(), *recent][:5]})
        runtime.store.put(namespace, PREFERENCES_KEY, value)
        return {"run_log": [_event("remember", "Saved preferences for future runs")]}

    # --- Intake and clarification --------------------------------------------------------------

    def intake(self, state: AgentState) -> AgentState:
        rounds = state.get("clarifications") or []
        prefs = state.get("preferences") or {}
        max_rounds = self.settings.max_clarify_rounds
        events = []
        model = None
        try:
            result = self.router.structured(
                IntakeAssessment,
                intake_messages(state["request_text"], rounds, prefs, max_rounds),
            )
            assessment, model = result.value, result.model
        except LLMUnavailableError:
            assessment = heuristic_intake(state["request_text"], rounds)
            events.append(
                _event(
                    "intake",
                    "No language model available; parsed request with a simple rule",
                    "warning",
                )
            )

        request = assessment.request
        assumptions = list(assessment.assumptions)
        if not request.country_code:
            inferred = to_country_code(request.location)
            if inferred:
                request = request.model_copy(update={"country_code": inferred})
        is_clear = (
            assessment.is_clear
            and bool(request.role)
            and bool(request.location or request.country_code)
        )
        questions = assessment.questions

        if not is_clear and len(rounds) >= max_rounds:
            is_clear = True
            assumptions.append(
                f"Proceeded after {len(rounds)} clarification round(s) without a fully specific "
                "answer, using the most common interpretation."
            )
            if not request.role:
                request = request.model_copy(
                    update={"role": state["request_text"].split(",")[0][:60]}
                )
                assumptions.append(f"Searched for the role as written: '{request.role}'.")
        if is_clear and not request.country_code:
            code = prefs.get("country_code") or "us"
            request = request.model_copy(update={"country_code": code})
            assumptions.append(f"Assumed the role is in {country_name(code)}.")
        if not is_clear and not questions:
            questions = default_questions(request)

        if is_clear:
            events.append(_event("intake", f"Request understood: {request.label()}", model=model))
        else:
            events.append(
                _event(
                    "intake",
                    f"Request needs clarification: asking {len(questions)} question(s)",
                    model=model,
                )
            )
        return {
            "request": request,
            "is_clear": is_clear,
            "pending_questions": [] if is_clear else questions,
            "assumptions": list(dict.fromkeys(assumptions)),
            "run_log": events,
        }

    def route_after_intake(self, state: AgentState) -> str:
        return "plan" if state.get("is_clear") else "clarify"

    def clarify(self, state: AgentState) -> AgentState:
        # interrupt() must come first: on resume the node re-runs from the top and interrupt()
        # returns the user's answer, so nothing before it may have side effects.
        questions = state.get("pending_questions") or []
        answer = interrupt(
            {
                "kind": "clarify",
                "questions": questions,
                "round": clarify_rounds(state) + 1,
                "max_rounds": self.settings.max_clarify_rounds,
                "request": state.get("request_text", ""),
            }
        )
        text = normalise_answer(answer, questions)
        vague = text.casefold().strip(" .!") in VAGUE_ANSWERS
        message = f"User answered: {text}" + (
            " (vague; will use sensible defaults)" if vague else ""
        )
        return {
            "clarifications": [ClarificationRound(questions=questions, answer=text)],
            "pending_questions": [],
            "run_log": [_event("clarify", message)],
        }

    # --- Search --------------------------------------------------------------------------------

    def plan(self, state: AgentState) -> AgentState:
        request: HiringRequest = state["request"]
        attempts = state.get("search_attempts") or []
        model = None
        try:
            result = self.router.structured(
                SearchPlan, plan_messages(request, attempts, self.settings.max_search_retries)
            )
            plan, model = result.value, result.model
        except LLMUnavailableError:
            plan = SearchPlan(
                title_variants=[request.role or state["request_text"]],
                location=request.location or "",
                country_code=request.country_code or "us",
                max_days_old=30,
                target_postings=100,
                rationale="Direct search for the requested role (no language model available).",
            )
        if request.country_code:
            plan = plan.model_copy(update={"country_code": request.country_code})
        if request.role and request.role.casefold() not in {
            t.casefold() for t in plan.title_variants
        }:
            plan = plan.model_copy(
                update={"title_variants": [request.role, *plan.title_variants][:5]}
            )
        if attempts:
            plan = ensure_broader(plan, attempts[-1].plan, len(attempts))
            if any(covered_by(plan, a.plan) for a in attempts):
                last = attempts[-1].plan
                where = last.location or f"all of {country_name(last.country_code)}"
                message = (
                    "No wider search left: earlier searches already covered these titles in "
                    f"{where} for the last {last.max_days_old} days, so the agent continues with "
                    f"the {attempts[-1].relevant_total} relevant postings found"
                )
                return {
                    "search_exhausted": True,
                    "run_log": [_event("plan", message, "warning", model)],
                }
            label = (
                f"Broadening search (retry {len(attempts)} of {self.settings.max_search_retries})"
            )
        else:
            label = "Search plan ready"
        where = plan.location or f"all of {country_name(plan.country_code)}"
        message = (
            f"{label}: {', '.join(plan.title_variants)} in {where}, last {plan.max_days_old} days"
        )
        return {"search_plan": plan, "run_log": [_event("plan", message, model=model)]}

    def route_after_plan(self, state: AgentState) -> str:
        """Pause for approval only on the first plan of a run that asked for it; broadened
        retries run without asking, so the user is interrupted at most once."""
        if state.get("search_exhausted"):
            return "compute_metrics"
        first_plan = not state.get("search_attempts")
        if state.get("review_plan") and first_plan and state.get("plan_review") is None:
            return "review_plan"
        return "fetch"

    def review_plan(self, state: AgentState) -> AgentState:
        # As in clarify, interrupt() comes first because the node re-runs from the top on resume.
        plan: SearchPlan = state["search_plan"]
        request = state.get("request")
        answer = interrupt(
            {
                "kind": "plan_review",
                "request": request.label() if request else state.get("request_text", ""),
                "plan": {
                    **plan.model_dump(),
                    "country": country_name(plan.country_code),
                },
                "editable": list(PLAN_EDIT_FIELDS),
            }
        )
        final, review = apply_plan_review(plan, answer)
        if review.approved_as_proposed:
            message = "User approved the search plan" + (f" ({review.note})" if review.note else "")
        else:
            message = "User edited the search plan: " + "; ".join(review.changes)
        level = "warning" if review.note else "info"
        return {
            "search_plan": final,
            "plan_review": review,
            "run_log": [_event("review_plan", message, level)],
        }

    def _run_tool_calls(self, tool, calls: list[dict]) -> tuple[list[SearchOutcome], list[str]]:
        outcomes, errors = [], []
        for call in calls:
            try:
                message = tool.invoke({**call, "type": "tool_call"})
            except Exception as exc:  # noqa: BLE001 - bad arguments from the model
                errors.append(f"tool call rejected: {type(exc).__name__}")
                continue
            if isinstance(message, ToolMessage) and isinstance(message.artifact, SearchOutcome):
                outcomes.append(message.artifact)
        return outcomes, errors

    def fetch(self, state: AgentState) -> AgentState:
        plan: SearchPlan = state["search_plan"]
        attempts = state.get("search_attempts") or []
        used = sum(a.api_calls for a in attempts)
        budget = CallBudget(self.settings.max_api_calls_per_run - used)
        tool = make_search_tool(self.deps.search, budget)
        max_calls = self.settings.max_tool_calls_per_search
        events, errors = [], []
        llm_planned, model = True, None

        calls: list[dict] = []
        try:
            result = self.router.with_tools([tool], fetch_messages(plan, max_calls))
            calls, model = list(result.value.tool_calls)[:max_calls], result.model
        except LLMUnavailableError:
            llm_planned = False
        outcomes, call_errors = self._run_tool_calls(tool, calls)
        errors += call_errors

        if not any(o.api_calls or o.cache_hits for o in outcomes):
            # The model was unavailable or produced unusable calls: execute the plan directly.
            if calls:
                events.append(
                    _event(
                        "fetch",
                        "Model tool calls were unusable; running the search plan directly",
                        "warning",
                    )
                )
            elif not llm_planned:
                events.append(
                    _event(
                        "fetch",
                        "No language model available; running the search plan directly",
                        "warning",
                    )
                )
            llm_planned = False
            direct = [
                {
                    "name": "search_jobs",
                    "id": f"direct-{i}",
                    "args": {
                        "title": title,
                        "location": plan.location,
                        "country": plan.country_code,
                        "max_days_old": plan.max_days_old,
                        "max_results": 50,
                    },
                }
                for i, title in enumerate(plan.title_variants[:max_calls])
            ]
            outcomes, call_errors = self._run_tool_calls(tool, direct)
            errors += call_errors

        new_postings = [p for o in outcomes for p in o.postings]
        unique, _ = dedupe([*(state.get("postings") or []), *new_postings])
        for outcome in outcomes:
            errors += outcome.errors
        attempt = SearchAttempt(
            attempt=len(attempts),
            plan=plan,
            providers_used=sorted({o.provider for o in outcomes if o.provider}),
            tool_calls=len(outcomes),
            llm_planned=llm_planned,
            api_calls=sum(o.api_calls for o in outcomes),
            cache_hits=sum(o.cache_hits for o in outcomes),
            fetched=len(new_postings),
            total_available=max((o.total_available or 0 for o in outcomes), default=0) or None,
            unique_total=len(unique),
            errors=list(dict.fromkeys(errors))[:10],
        )
        provisional = {**state, "postings": unique, "search_attempts": [*attempts, attempt]}
        attempt.relevant_total = len(relevant_postings(provisional))

        providers = ", ".join(attempt.providers_used) or "no provider"
        events.append(
            _event(
                "fetch",
                f"Search {len(attempts) + 1}: {attempt.tool_calls} tool call(s) via {providers}; "
                f"{attempt.fetched} postings fetched ({attempt.api_calls} API call(s), "
                f"{attempt.cache_hits} from cache); {attempt.relevant_total} relevant unique so far",
                model=model,
            )
        )
        for error in attempt.errors[:3]:
            events.append(_event("fetch", f"Data source issue: {error}", "warning"))
        return {"postings": unique, "search_attempts": [attempt], "run_log": events}

    def route_after_fetch(self, state: AgentState) -> str:
        last = state["search_attempts"][-1]
        if last.relevant_total >= self.settings.min_relevant_postings:
            return "compute_metrics"
        if search_retries(state) >= self.settings.max_search_retries:
            return "compute_metrics"
        if any("budget" in e for e in last.errors):
            return "compute_metrics"
        return "plan"

    # --- Analysis ------------------------------------------------------------------------------

    def target_currency(self, state: AgentState) -> str:
        request = state.get("request")
        prefs = state.get("preferences") or {}
        return (
            (request.currency if request else None)
            or prefs.get("currency")
            or currency_for(request.country_code if request else None)
        )

    def compute_metrics(self, state: AgentState) -> AgentState:
        postings = relevant_postings(state, self.settings.max_postings)
        currency, now = self.target_currency(state), datetime.now(UTC)
        metrics = compute_market_metrics(
            postings, state.get("search_attempts") or [], currency, self.deps.fx, now
        )
        index = index_postings(postings, metrics, currency, self.deps.fx, now)
        s = metrics.salary
        pay = (
            f"median {briefing.money(s.median, s.currency or '')}/yr from {s.disclosed} "
            f"disclosed salaries"
            if s.median
            else "no disclosed salaries"
        )
        message = (
            f"Computed metrics for {metrics.relevant_postings} relevant postings: "
            f"{metrics.distinct_employers} employers, {pay}"
        )
        batches = -(-len(postings) // self.settings.analysis_batch_size) if postings else 0
        events = [_event("analyze", message)]
        dropped, terms = excluded_postings(state)
        if dropped:
            events.append(
                _event(
                    "analyze",
                    f"{left_out(len(dropped))} ({', '.join(terms)})",
                )
            )
        total = len(relevant_postings(state))
        if total > len(postings):
            events.append(
                _event(
                    "analyze",
                    f"Analysing the first {len(postings)} of {total} relevant postings "
                    "(per-run limit)",
                    "warning",
                )
            )
        if batches:
            events.append(
                _event(
                    "analyze",
                    f"Extracting skills in {batches} parallel batch(es) "
                    f"of up to {self.settings.analysis_batch_size}",
                )
            )
        return {"metrics": metrics, "posting_index": index, "run_log": events}

    def fan_out(self, state: AgentState) -> list[Send] | str:
        postings = relevant_postings(state, self.settings.max_postings)
        if not postings:
            return "merge_skills"
        size = self.settings.analysis_batch_size
        role = state["request"].role or state["request_text"]
        return [
            Send(
                "analyze_batch",
                BatchInput(batch_index=i, postings=postings[start : start + size], role=role),
            )
            for i, start in enumerate(range(0, len(postings), size))
        ]

    def analyze_batch(self, payload: BatchInput) -> AgentState:
        postings = payload["postings"]
        ids = {p.id for p in postings}
        from_model: dict[str, list[str]] = {}
        error, model = None, None
        try:
            result = self.router.structured(
                SkillExtraction, skills_messages(postings, payload["role"])
            )
            model = result.model
            for item in result.value.postings:
                if item.posting_id in ids:
                    from_model[item.posting_id] = item.skills
        except LLMUnavailableError as exc:
            error = f"LLM unavailable, keyword matching only ({len(exc.failures)} failures)"
        missing = sum(1 for p in postings if p.id not in from_model)
        if missing and not error:
            error = f"{missing} posting(s) missing from model output; keyword matching used"
        # Union of the model's open-vocabulary extraction and the curated keyword matcher:
        # the model finds unusual skills, the matcher guarantees recall for common ones.
        by_posting = {
            p.id: normalise_skills([*from_model.get(p.id, []), *keyword_skills(p)])
            for p in postings
        }
        result_obj = BatchResult(
            batch_index=payload["batch_index"],
            posting_ids=[p.id for p in postings],
            skills_by_posting=by_posting,
            model=model,
            error=error,
        )
        level = "warning" if error and not model else "info"
        message = (
            f"Batch {payload['batch_index'] + 1}: skills extracted for {len(postings)} postings"
        )
        if error:
            message += f" ({error})"
        return {
            "batch_results": [result_obj],
            "run_log": [_event("analyze", message, level, model)],
        }

    def merge_skills(self, state: AgentState) -> AgentState:
        latest: dict[int, BatchResult] = {}
        for result in state.get("batch_results") or []:
            latest[result.batch_index] = result
        merged: dict[str, list[str]] = {}
        for result in latest.values():
            merged.update(result.skills_by_posting)
        analysed = sum(len(r.posting_ids) for r in latest.values())
        skills, with_skills = count_skills(merged)
        top = ", ".join(f"{s.skill} ({s.postings})" for s in skills[:5]) or "none found"
        message = f"Skills mentioned in {with_skills} of {analysed} postings; top: {top}"
        # Same once-per-posting, case-insensitive matching as count_skills.
        wanted = {s.skill.casefold(): s.skill for s in skills}
        by_skill: dict[str, list[str]] = {s.skill: [] for s in skills}
        for posting_id, names in merged.items():
            for key in {n.casefold() for n in names} & wanted.keys():
                by_skill[wanted[key]].append(posting_id)
        index = state.get("posting_index") or PostingIndex()
        index = index.model_copy(
            update={
                "skills": by_skill,
                "groups": {**index.groups, "with_skills": [i for i, n in merged.items() if n]},
            }
        )
        return {
            "skills": skills,
            "skill_coverage": with_skills,
            "posting_index": index,
            "run_log": [_event("analyze", message)],
        }

    # --- Brief ---------------------------------------------------------------------------------

    def _run_notes(
        self, state: AgentState, postings_analysed: int, caveats: list[str], brief_model: str | None
    ) -> RunNotes:
        attempts = state.get("search_attempts") or []
        models = [e.model for e in state.get("run_log") or [] if e.model]
        if brief_model:
            models.append(brief_model)
        providers = sorted({p for a in attempts for p in a.providers_used})
        return RunNotes(
            clarifications=state.get("clarifications") or [],
            assumptions=state.get("assumptions") or [],
            search_attempts=len(attempts),
            broadened=len(attempts) > 1,
            postings_fetched=sum(a.fetched for a in attempts),
            postings_analysed=postings_analysed,
            providers_used=providers,
            models_used=list(dict.fromkeys(models)),
            plan_review=state.get("plan_review"),
            caveats=caveats,
        )

    def _caveats(self, state: AgentState, analysed: int) -> list[str]:
        metrics = state["metrics"]
        s = metrics.salary
        attempts = state.get("search_attempts") or []
        caveats = []
        n = metrics.relevant_postings
        if n == 0:
            caveats.append(
                f"No relevant postings after {len(attempts)} search(es), so this brief has no "
                "market figures."
            )
        elif n < self.settings.min_relevant_postings:
            caveats.append(
                f"Thin evidence: only {n} relevant postings after {len(attempts)} search(es), so "
                "findings are directional only."
            )
        if n and s.disclosed == 0:
            caveats.append("No postings disclosed pay, so no salary band is recommended.")
        elif s.disclosed < briefing.MIN_SALARIES_FOR_BAND:
            caveats.append(
                f"Only {s.disclosed} posting(s) disclosed pay; too few for a salary band."
            )
        elif s.disclosed < self.settings.confidence_medium_min:
            caveats.append(f"Pay figures rest on only {s.disclosed} disclosed salaries.")
        if s.estimates_excluded:
            caveats.append(f"{s.estimates_excluded} provider-estimated salaries were excluded.")
        if s.converted_periods:
            parts = ", ".join(f"{v} {k}ly" for k, v in s.converted_periods.items())
            caveats.append(
                f"Converted {parts} salaries to annual (2,080 hours, 260 days, 52 weeks "
                "or 12 months per year)."
            )
        if s.currency_converted_from:
            parts = ", ".join(f"{v} from {k}" for k, v in s.currency_converted_from.items())
            caveats.append(
                f"Converted salaries to {s.currency} ({parts}) using {self.deps.fx.source}."
            )
        if metrics.sources.get("jooble"):
            caveats.append(
                "Jooble salaries are parsed from free text and its dates are last-updated dates."
            )
        coverage = state.get("skill_coverage", 0)
        if analysed:
            caveats.append(
                f"Job APIs return only short description snippets: {coverage} of {analysed} "
                "postings name any specific skill, so skill shares are measured over those "
                "postings and rarer skills are undercounted."
            )
        fallback_batches = [r for r in state.get("batch_results") or [] if r.error and not r.model]
        if fallback_batches:
            caveats.append(
                f"{len(fallback_batches)} skill batch(es) used keyword matching because "
                "no language model was available."
            )
        if attempts and not any(a.providers_used for a in attempts):
            errors = [e for a in attempts for e in a.errors]
            if errors:
                caveats.append(f"No job board answered: {errors[0]}.")
        if any("budget" in e for a in attempts for e in a.errors):
            caveats.append("The per-run API call budget was reached, so the search stopped early.")
        if state.get("search_exhausted"):
            caveats.append(
                f"Stopped broadening after {len(attempts)} search(es): the last one already "
                "covered the widest search available, so another retry would only repeat it."
            )
        dropped, terms = excluded_postings(state)
        if dropped:
            caveats.append(f"{left_out(len(dropped))} ({', '.join(terms)}).")
        total = len(relevant_postings(state))
        if total > analysed:
            caveats.append(
                f"Analysed the first {analysed} of {total} relevant postings, the per-run limit "
                "(MAX_POSTINGS)."
            )
        return caveats

    def write_brief(self, state: AgentState) -> AgentState:
        request: HiringRequest = state["request"]
        metrics = state["metrics"]
        skills = state.get("skills") or []
        postings = relevant_postings(state, self.settings.max_postings)
        analysed = len(postings)
        coverage = state.get("skill_coverage", 0)
        index = state.get("posting_index")
        evidence = briefing.build_evidence(metrics, skills, analysed, coverage, index)
        titles = briefing.common_titles(postings)
        caveats = self._caveats(state, analysed)
        extra_sources = [state.get("request_text", ""), *titles]
        events = []
        model = None
        searches = len(state.get("search_attempts") or [])
        try:
            if not postings:
                # Nothing to describe: a model would only be dressing up zeros.
                draft = briefing.no_data_draft(request, metrics, searches)
                events.append(
                    _event("brief", "No matching postings; wrote a no-data brief without the model")
                )
            else:
                result = self.router.structured(
                    BriefDraft,
                    brief_messages(
                        request.label(),
                        [r.as_dict() for r in evidence],
                        briefing.outlook_signals(metrics, self.settings.min_relevant_postings),
                        titles,
                        caveats,
                    ),
                    validate=briefing.draft_validator(evidence, extra_sources),
                )
                draft, model = result.value, result.model
        except LLMUnavailableError:
            draft = briefing.fallback_draft(request, metrics, evidence, skills, titles)
            caveats.append(
                "The narrative was generated from templates because no language model "
                "was available; all numbers are still computed from the postings."
            )
            events.append(
                _event("brief", "No language model available; used rule-based brief", "warning")
            )

        insights, dropped = briefing.assemble_insights(
            draft, evidence, extra_sources, self.settings
        )
        if dropped:
            events.append(
                _event(
                    "brief",
                    f"Dropped {len(dropped)} insight(s) whose numbers could "
                    "not be traced to the evidence",
                    "warning",
                )
            )
        if not insights:
            fallback = briefing.fallback_draft(request, metrics, evidence, skills, titles)
            insights, _ = briefing.assemble_insights(
                fallback, evidence, extra_sources, self.settings
            )

        thin = briefing.thin_evidence_outlook(
            metrics.relevant_postings, searches, searches > 1, self.settings.min_relevant_postings
        )
        if thin:
            draft = draft.model_copy(update={"hiring_outlook": thin[0], "outlook_reason": thin[1]})

        notes = self._run_notes(state, analysed, caveats, model)
        brief = briefing.build_brief(
            request=request,
            request_text=state.get("request_text", ""),
            draft=draft,
            insights=insights,
            metrics=metrics,
            skills=skills,
            skill_coverage=coverage,
            postings=postings,
            notes=notes,
            index=index,
            evidence=evidence,
        )
        events.append(
            _event(
                "brief",
                f"Brief ready: outlook {brief.hiring_outlook}, {len(insights)} insights",
                model=model,
            )
        )
        return {"brief": brief, "brief_markdown": render_markdown(brief), "run_log": events}
