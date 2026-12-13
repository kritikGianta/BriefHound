"""Pydantic models shared across the agent.

Models suffixed with Draft or named *Assessment / *Plan / *Extraction are produced by the LLM via
structured output; they are lenient (clamp, trim, normalise) so a slightly-off answer is repaired
rather than rejected. Everything else is assembled in Python and is the source of truth for numbers.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

WorkMode = Literal["remote", "hybrid", "onsite"]
Confidence = Literal["High", "Medium", "Low"]
Outlook = Literal["Favourable", "Competitive", "Hard to fill"]
SalaryPeriod = Literal["year", "month", "week", "day", "hour"]
Dimension = Literal["demand", "compensation", "skills", "competition"]
JobSource = Literal["adzuna", "jooble"]


def _clean_str(value: object) -> object:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _capitalise_if_lower(value: object) -> object:
    """'bengaluru' -> 'Bengaluru'. Text with any capitals is kept as the user or model wrote it."""
    if isinstance(value, str) and value == value.lower():
        return " ".join(word[:1].upper() + word[1:] for word in value.split(" "))
    return value


def _dedupe(items: list[str], limit: int | None = None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = item.strip()
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
    return out[:limit] if limit else out


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


# --- Request and clarification ---------------------------------------------------------------


class HiringRequest(BaseModel):
    role: str | None = Field(
        default=None,
        description="Specific job role, e.g. 'Data Analyst' or 'Civil Engineer'. Null if missing.",
    )
    location: str | None = Field(
        default=None,
        description="City, region or country exactly as the user means it. Null if missing.",
    )
    country_code: str | None = Field(
        default=None,
        description="ISO 3166-1 alpha-2 country code in lowercase, e.g. 'in', 'us', 'gb'.",
    )
    seniority: str | None = Field(
        default=None, description="Seniority such as junior, mid, senior, lead. Null if not given."
    )
    work_mode: WorkMode | None = Field(default=None, description="remote, hybrid or onsite.")
    currency: str | None = Field(
        default=None, description="ISO 4217 currency code in uppercase if the user asked for one."
    )
    notes: str | None = Field(default=None, description="Any other constraint the user stated.")

    _strip = field_validator("role", "location", "seniority", "notes", mode="before")(_clean_str)
    _capitalise = field_validator("role", "location", mode="after")(_capitalise_if_lower)

    @field_validator("country_code", mode="before")
    @classmethod
    def _country(cls, value: object) -> str | None:
        value = _clean_str(value)
        if isinstance(value, str) and len(value) == 2 and value.isalpha():
            return value.lower()
        return None

    @field_validator("currency", mode="before")
    @classmethod
    def _currency(cls, value: object) -> str | None:
        value = _clean_str(value)
        if isinstance(value, str) and len(value) == 3 and value.isalpha():
            return value.upper()
        return None

    @field_validator("work_mode", mode="before")
    @classmethod
    def _work_mode(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip().lower().replace("-", "").replace(" ", "")
            return {"onsite": "onsite", "office": "onsite", "inoffice": "onsite"}.get(value, value)
        return value

    def label(self) -> str:
        parts = [p for p in (self.seniority, self.role) if p]
        where = self.location or (self.country_code or "").upper()
        return " ".join(parts) + (f", {where}" if where else "")


class IntakeAssessment(BaseModel):
    """LLM output: the parsed request plus a judgement on whether it is specific enough."""

    request: HiringRequest
    is_clear: bool = Field(
        description="True only if the role is a specific occupation and the location is "
        "unambiguous enough to search."
    )
    ambiguities: list[str] = Field(
        default_factory=list, description="What is unclear, one short phrase each."
    )
    questions: list[str] = Field(
        default_factory=list,
        description="1 to 3 short, targeted questions when is_clear is false; empty otherwise.",
    )
    assumptions: list[str] = Field(
        default_factory=list,
        description="Reasonable defaults you assume for details the user did not give.",
    )

    @field_validator("questions", mode="after")
    @classmethod
    def _limit_questions(cls, value: list[str]) -> list[str]:
        return _dedupe(value, limit=3)

    @field_validator("ambiguities", "assumptions", mode="after")
    @classmethod
    def _clean_lists(cls, value: list[str]) -> list[str]:
        return _dedupe(value, limit=8)


class ClarificationRound(BaseModel):
    questions: list[str]
    answer: str


# --- Search ------------------------------------------------------------------------------------


class SearchPlan(BaseModel):
    """LLM output: what to search for. Ranges are clamped rather than rejected."""

    title_variants: list[str] = Field(
        description="1 to 5 job titles to search, the most specific and common first."
    )
    location: str = Field(
        description="Location to pass to the jobs API. Empty string means the whole country."
    )
    country_code: str = Field(description="ISO 3166-1 alpha-2 country code in lowercase.")
    max_days_old: int = Field(description="Only postings newer than this many days (7 to 90).")
    target_postings: int = Field(description="How many unique postings to aim for (20 to 400).")
    rationale: str = Field(description="One sentence on why this plan fits the request.")
    exclude_terms: list[str] = Field(
        default_factory=list,
        description=(
            "Up to 8 single words or short phrases that, when they appear in a posting title, "
            "mean a different job from the one requested (for 'Registered Nurse': 'veterinary', "
            "'dental', 'student'). Never a word from the requested role itself."
        ),
    )

    @field_validator("title_variants", mode="after")
    @classmethod
    def _titles(cls, value: list[str]) -> list[str]:
        titles = _dedupe(value, limit=5)
        if not titles:
            raise ValueError("title_variants must contain at least one title")
        return titles

    @field_validator("location", mode="before")
    @classmethod
    def _location(cls, value: object) -> str:
        return "" if value is None else str(value).strip()

    @field_validator("country_code", mode="before")
    @classmethod
    def _country(cls, value: object) -> str:
        if not isinstance(value, str) or len(value.strip()) != 2:
            raise ValueError("country_code must be a 2-letter ISO code")
        return value.strip().lower()

    @field_validator("max_days_old", mode="after")
    @classmethod
    def _days(cls, value: int) -> int:
        return _clamp(value, 7, 90)

    @field_validator("exclude_terms", mode="before")
    @classmethod
    def _exclude(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            value = value.split(",")
        terms = [" ".join(str(t).casefold().split()) for t in value]
        return _dedupe([t for t in terms if t], limit=8)

    @field_validator("target_postings", mode="after")
    @classmethod
    def _target(cls, value: int) -> int:
        return _clamp(value, 20, 400)


class PlanReview(BaseModel):
    """What the user did at the optional plan-approval pause."""

    approved_as_proposed: bool
    changes: list[str] = Field(default_factory=list, description="One line per edited field.")
    note: str | None = None


class Posting(BaseModel):
    """A normalised job posting from any provider."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="'<source>:<provider id>', stable across fetches.")
    source: JobSource
    title: str
    company: str | None = None
    location: str | None = None
    description: str = ""
    url: str | None = None
    created: datetime | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: SalaryPeriod | None = None
    salary_is_estimate: bool = Field(
        default=False, description="True when the provider predicted the salary (not disclosed)."
    )
    salary_text: str | None = None
    contract_type: str | None = None


class SearchAttempt(BaseModel):
    attempt: int = Field(description="0 for the first search, 1 and 2 for broadened retries.")
    plan: SearchPlan
    providers_used: list[str] = Field(default_factory=list)
    tool_calls: int = 0
    llm_planned: bool = Field(
        default=True, description="False when the plan was executed directly (LLM unavailable)."
    )
    api_calls: int = 0
    cache_hits: int = 0
    fetched: int = Field(default=0, description="Raw postings returned in this attempt.")
    total_available: int | None = Field(
        default=None, description="Largest match count reported by a provider."
    )
    unique_total: int = Field(default=0, description="Unique postings after this attempt.")
    relevant_total: int = Field(default=0, description="Relevant unique postings so far.")
    errors: list[str] = Field(default_factory=list)


# --- Deterministic metrics (computed in Python) ------------------------------------------------


class EmployerCount(BaseModel):
    name: str
    postings: int


class RecencyStats(BaseModel):
    within_7_days: int = 0
    within_30_days: int = 0
    older: int = 0
    unknown: int = 0
    newest: datetime | None = None
    oldest: datetime | None = None


class SalaryStats(BaseModel):
    currency: str | None = None
    period: Literal["year"] = "year"
    postings_considered: int = 0
    disclosed: int = Field(default=0, description="Postings with a real (non-estimated) salary.")
    disclosed_share: float = 0.0
    estimates_excluded: int = 0
    converted_periods: dict[str, int] = Field(
        default_factory=dict, description="How many disclosed salaries were converted per period."
    )
    currency_converted_from: dict[str, int] = Field(default_factory=dict)
    p25: float | None = None
    median: float | None = None
    p75: float | None = None
    minimum: float | None = None
    maximum: float | None = None


class MarketMetrics(BaseModel):
    postings_fetched: int
    duplicates_removed: int
    relevant_postings: int
    filtered_irrelevant: int = 0
    total_available: int | None = Field(
        default=None, description="Market-size signal: matches reported by the provider."
    )
    sources: dict[str, int] = Field(default_factory=dict)
    recency: RecencyStats
    top_employers: list[EmployerCount] = Field(default_factory=list)
    distinct_employers: int = 0
    postings_with_employer: int = 0
    top5_employer_share: float = 0.0
    salary: SalaryStats


# --- Skills (LLM extraction per batch, counted in Python) --------------------------------------


class PostingSkills(BaseModel):
    posting_id: str
    skills: list[str] = Field(default_factory=list)

    @field_validator("skills", mode="after")
    @classmethod
    def _skills(cls, value: list[str]) -> list[str]:
        return _dedupe(value, limit=25)


class SkillExtraction(BaseModel):
    """LLM output for one batch of postings."""

    postings: list[PostingSkills] = Field(
        description="One entry per posting id given, with its required skills."
    )


class BatchResult(BaseModel):
    batch_index: int
    posting_ids: list[str]
    skills_by_posting: dict[str, list[str]] = Field(default_factory=dict)
    model: str | None = None
    error: str | None = None


class SkillCount(BaseModel):
    skill: str
    postings: int
    share: float


class PostingIndex(BaseModel):
    """Which postings sit behind each figure, so every insight can link to its postings.

    groups maps a named subset (e.g. 'last_7_days', 'pay_disclosed') to posting ids, annual_pay
    holds each disclosed salary as counted in the pay statistics, and skills maps a skill to the
    postings that request it.
    """

    groups: dict[str, list[str]] = Field(default_factory=dict)
    annual_pay: dict[str, float] = Field(default_factory=dict)
    skills: dict[str, list[str]] = Field(default_factory=dict)


# --- Brief -------------------------------------------------------------------------------------


class InsightDraft(BaseModel):
    dimension: Dimension
    finding: str = Field(description="One specific sentence that quotes numbers from the evidence.")
    evidence_keys: list[str] = Field(
        description="Keys from the evidence table that support this finding."
    )


class BriefDraft(BaseModel):
    """LLM output: wording and judgement only. Numbers come from the evidence table."""

    summary: str = Field(description="2 to 3 sentences on the market for this role and location.")
    insights: list[InsightDraft] = Field(description="4 to 7 insights across all dimensions.")
    recommended_title: str
    title_rationale: str = Field(description="One sentence.")
    lead_skills: list[str] = Field(
        description="3 to 8 skills to lead the job description with, taken from the skills table."
    )
    hiring_outlook: Outlook
    outlook_reason: str = Field(description="One line that cites the signals behind the outlook.")

    @field_validator("lead_skills", mode="after")
    @classmethod
    def _lead(cls, value: list[str]) -> list[str]:
        return _dedupe(value, limit=8)


class EvidenceItem(BaseModel):
    """One row of the evidence table: a computed figure and the postings it counts."""

    key: str
    dimension: Dimension
    value: str = Field(description="The figure in words, with its exact numbers.")
    supporting_postings: int
    posting_ids: list[str] = Field(default_factory=list)


class Insight(BaseModel):
    dimension: Dimension
    finding: str
    confidence: Confidence
    supporting_postings: int
    evidence_keys: list[str]
    posting_ids: list[str] = Field(
        default_factory=list,
        description="Union of the postings behind the cited evidence rows (see evidence_table).",
    )


class SalaryBand(BaseModel):
    low: float
    high: float
    currency: str
    period: Literal["year"] = "year"
    basis: str


class Recommendations(BaseModel):
    job_title: str
    title_rationale: str
    salary_band: SalaryBand | None
    lead_skills: list[str]
    lead_skills_note: str | None = Field(
        default=None, description="Why no lead skills are recommended, when the list is empty."
    )


class RunNotes(BaseModel):
    clarifications: list[ClarificationRound] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    search_attempts: int = 0
    broadened: bool = False
    postings_fetched: int = 0
    postings_analysed: int = 0
    providers_used: list[str] = Field(default_factory=list)
    models_used: list[str] = Field(default_factory=list)
    plan_review: PlanReview | None = Field(
        default=None, description="Set when the user was asked to approve the search plan."
    )
    caveats: list[str] = Field(default_factory=list)


class PostingRef(BaseModel):
    id: str
    title: str
    company: str | None
    location: str | None
    url: str | None
    source: JobSource
    posted: datetime | None = None
    annual_pay: float | None = Field(
        default=None, description="Disclosed pay, annualised in the brief's currency."
    )


class MarketBrief(BaseModel):
    role: str
    location: str
    generated_at: datetime
    summary: str
    insights: list[Insight]
    recommendations: Recommendations
    hiring_outlook: Outlook
    outlook_reason: str
    top_skills: list[SkillCount]
    postings_with_skills: int = Field(
        default=0, description="Postings naming at least one skill; denominator of skill shares."
    )
    metrics: MarketMetrics
    run_notes: RunNotes
    evidence: list[PostingRef]
    evidence_table: list[EvidenceItem] = Field(
        default_factory=list,
        description="Every computed figure the insights could cite, with the postings behind it.",
    )


class RunEvent(BaseModel):
    node: str
    message: str
    level: Literal["info", "warning", "error"] = "info"
    model: str | None = Field(default=None, description="LLM that produced this step, if any.")
