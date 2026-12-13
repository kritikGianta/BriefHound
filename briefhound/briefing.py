"""Turning metrics into a brief.

The evidence table is the contract between Python and the LLM: every row has a key, a sentence
with the exact numbers, and the number of postings behind it. The LLM may only cite keys and copy
numbers; confidence tags are then computed here from the cited rows' posting counts. Each row also
carries the ids of those postings (never sent to the LLM), so an insight links to its postings.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from briefhound.analytics import is_relevant
from briefhound.config import Settings
from briefhound.jobs.countries import country_name
from briefhound.schemas import (
    BriefDraft,
    Confidence,
    Dimension,
    EvidenceItem,
    HiringRequest,
    Insight,
    MarketBrief,
    MarketMetrics,
    Outlook,
    Posting,
    PostingIndex,
    PostingRef,
    Recommendations,
    RunNotes,
    SalaryBand,
    SkillCount,
)

MIN_SALARIES_FOR_BAND = 3
# Fewer postings than this naming any skill is an anecdote, not a basis for a job description.
MIN_POSTINGS_FOR_LEAD_SKILLS = 5


@dataclass(frozen=True)
class EvidenceRow:
    key: str
    dimension: Dimension
    value: str
    supporting_postings: int
    posting_ids: tuple[str, ...] = field(default=(), compare=False)

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "dimension": self.dimension,
            "value": self.value,
            "supporting_postings": self.supporting_postings,
        }


def money(value: float | None, currency: str) -> str:
    return f"{currency} {value:,.0f}" if value is not None else "n/a"


def pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "0%"


def _slug(text: str) -> str:
    """'C++' -> 'cpp', 'C#' -> 'csharp', 'Data Modeling' -> 'data_modeling'. The symbols are
    spelled out so C, C++ and C# get distinct evidence keys."""
    text = text.casefold().replace("+", "p").replace("#", "sharp")
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


# Which PostingIndex group holds the postings behind each evidence row (skill rows use
# PostingIndex.skills instead).
_ROW_GROUPS = {
    "demand.relevant_postings": "all",
    "demand.market_size": "all",
    "demand.posted_last_7_days": "last_7_days",
    "demand.posted_last_30_days": "last_30_days",
    "competition.top_employers": "top5_employers",
    "competition.distinct_employers": "with_employer",
    "competition.top5_share": "top5_employers",
    "pay.disclosure": "pay_disclosed",
    "pay.median": "pay_disclosed",
    "pay.middle_50": "pay_disclosed",
    "pay.range": "pay_disclosed",
    "skills.coverage": "with_skills",
}


def skill_key(skill: str) -> str:
    return f"skill.{_slug(skill)}"


def _attach_postings(
    rows: list[EvidenceRow], skills: list[SkillCount], index: PostingIndex
) -> list[EvidenceRow]:
    by_slug = {skill_key(s.skill): index.skills.get(s.skill, []) for s in skills}
    out = []
    for row in rows:
        ids = by_slug.get(row.key) or index.groups.get(_ROW_GROUPS.get(row.key, ""), [])
        out.append(
            EvidenceRow(row.key, row.dimension, row.value, row.supporting_postings, tuple(ids))
        )
    return out


def build_evidence(
    metrics: MarketMetrics,
    skills: list[SkillCount],
    analysed: int,
    with_skills: int,
    index: PostingIndex | None = None,
) -> list[EvidenceRow]:
    """with_skills is the number of postings naming at least one skill; it is the denominator
    and the confidence basis for every skill row. With an index, each row also lists the ids of
    the postings it counts."""
    rows: list[EvidenceRow] = []
    n = metrics.relevant_postings
    rows.append(
        EvidenceRow("demand.relevant_postings", "demand", f"{n} relevant postings analysed", n)
    )
    if n == 0:
        # Nothing matched: the job board's total and "0 of 0" pay rows would only mislead.
        unmatched = metrics.filtered_irrelevant
        if unmatched:
            rows.append(
                EvidenceRow(
                    "demand.unmatched",
                    "demand",
                    f"none of the {unmatched} postings returned for the searched titles had a "
                    "matching job title",
                    0,
                )
            )
        return rows
    if metrics.total_available:
        rows.append(
            EvidenceRow(
                "demand.market_size",
                "demand",
                f"{metrics.total_available:,} matching postings reported by the job board",
                n,
            )
        )
    rec = metrics.recency
    dated = n - rec.unknown
    if dated:
        rows.append(
            EvidenceRow(
                "demand.posted_last_7_days",
                "demand",
                f"{rec.within_7_days} of {dated} dated postings ({pct(rec.within_7_days, dated)}) "
                "were posted in the last 7 days",
                dated,
            )
        )
        last30 = rec.within_7_days + rec.within_30_days
        rows.append(
            EvidenceRow(
                "demand.posted_last_30_days",
                "demand",
                f"{last30} of {dated} dated postings ({pct(last30, dated)}) were posted in the last "
                "30 days",
                dated,
            )
        )
    named = metrics.postings_with_employer
    if metrics.top_employers:
        top = ", ".join(f"{e.name} ({e.postings})" for e in metrics.top_employers[:5])
        rows.append(
            EvidenceRow(
                "competition.top_employers",
                "competition",
                f"top hiring employers by postings: {top}",
                named,
            )
        )
        rows.append(
            EvidenceRow(
                "competition.distinct_employers",
                "competition",
                f"{metrics.distinct_employers} distinct employers across {named} postings that name "
                "an employer",
                named,
            )
        )
        top5 = round(metrics.top5_employer_share * named)
        rows.append(
            EvidenceRow(
                "competition.top5_share",
                "competition",
                f"the top 5 employers account for {top5} of {named} postings ({pct(top5, named)})",
                named,
            )
        )
    s = metrics.salary
    ccy = s.currency or "USD"
    rows.append(
        EvidenceRow(
            "pay.disclosure",
            "compensation",
            f"{s.disclosed} of {n} postings ({pct(s.disclosed, n)}) disclose pay",
            n,
        )
    )
    if s.median is not None:
        rows.append(
            EvidenceRow(
                "pay.median",
                "compensation",
                f"median disclosed pay is {money(s.median, ccy)} per year",
                s.disclosed,
            )
        )
        rows.append(
            EvidenceRow(
                "pay.middle_50",
                "compensation",
                f"the middle 50% of disclosed pay is {money(s.p25, ccy)} to {money(s.p75, ccy)} "
                "per year",
                s.disclosed,
            )
        )
        rows.append(
            EvidenceRow(
                "pay.range",
                "compensation",
                f"disclosed pay ranges from {money(s.minimum, ccy)} to {money(s.maximum, ccy)} per "
                "year",
                s.disclosed,
            )
        )
    if analysed:
        rows.append(
            EvidenceRow(
                "skills.coverage",
                "skills",
                f"{with_skills} of {analysed} postings ({pct(with_skills, analysed)}) name at "
                "least one specific skill in the text the job board returns",
                analysed,
            )
        )
    for skill in skills[:15]:
        rows.append(
            EvidenceRow(
                skill_key(skill.skill),
                "skills",
                f"{skill.skill} is requested in {skill.postings} of {with_skills} postings that "
                f"name skills ({pct(skill.postings, with_skills)})",
                with_skills,
            )
        )
    return _attach_postings(rows, skills, index) if index else rows


def confidence_for(support: int, settings: Settings) -> Confidence:
    if support >= settings.confidence_high_min:
        return "High"
    if support >= settings.confidence_medium_min:
        return "Medium"
    return "Low"


# --- Number traceability ----------------------------------------------------------------------

_NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(k\b|m\b|lakh|lpa)?", re.IGNORECASE)
_SCALES = {"k": 1e3, "m": 1e6, "lakh": 1e5, "lpa": 1e5}


def _numbers(text: str) -> list[tuple[str, float]]:
    found = []
    for match in _NUM.finditer(text):
        raw = match.group(1).rstrip(",")
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        found.append(
            (match.group(0).strip(), value * _SCALES.get((match.group(2) or "").lower(), 1))
        )
    return found


def untraceable_numbers(text: str, allowed_sources: list[str]) -> list[str]:
    """Numbers in text that do not appear (within rounding) in any allowed source string.
    Small integers (<= 10) and years are allowed: 'top 5', '3 skills', '2026'."""
    allowed = [v for source in allowed_sources for _, v in _numbers(source)]
    bad = []
    for raw, value in _numbers(text):
        if value <= 10 or 1990 <= value <= 2100:
            continue
        if not any(abs(value - a) <= max(0.51, 0.006 * a) for a in allowed):
            bad.append(raw)
    return bad


# --- Outlook ----------------------------------------------------------------------------------


def estimated_demand(metrics: MarketMetrics) -> int:
    """The job board's total counts every match for the search words, relevant or not. Scale it
    by the share of fetched postings that were relevant, so 166 board matches of which none had
    the right title count as no demand rather than as a busy market."""
    n = metrics.relevant_postings
    unique = n + metrics.filtered_irrelevant
    if not metrics.total_available or not unique:
        return n
    return max(n, round(metrics.total_available * n / unique))


def outlook_signals(metrics: MarketMetrics, min_relevant: int = 0) -> dict:
    rec = metrics.recency
    dated = metrics.relevant_postings - rec.unknown
    fresh = round(rec.within_7_days / dated, 2) if dated else None
    s = metrics.salary
    spread = round(s.p75 / s.p25, 2) if s.p25 and s.p75 and s.p25 > 0 else None
    demand = estimated_demand(metrics)
    thin = metrics.relevant_postings < min_relevant
    return {
        "relevant_postings": metrics.relevant_postings,
        "market_size_reported": metrics.total_available,
        "estimated_relevant_market": demand,
        "share_posted_last_7_days": fresh,
        "distinct_employers": metrics.distinct_employers,
        "top5_employer_share": metrics.top5_employer_share,
        "salaries_disclosed": s.disclosed,
        "pay_p75_to_p25_ratio": spread,
        "thin_evidence": thin,
        "heuristic_outlook": (
            "Hard to fill" if thin else heuristic_outlook(demand, fresh, metrics.distinct_employers)
        ),
    }


def thin_evidence_outlook(
    relevant: int, searches: int, broadened: bool, min_relevant: int
) -> tuple[Outlook, str] | None:
    """Below min_relevant postings the demand signals are noise. A role that stays this rarely
    advertised after broadening is a specialised profile, which is what Hard to fill describes
    (scarce talent, long time-to-hire). The reason says plainly that the call is low-confidence."""
    if relevant >= min_relevant:
        return None
    found = "No postings" if relevant == 0 else f"Only {relevant} posting" + "s" * (relevant != 1)
    tries = f"{searches} search" + "es" * (searches != 1)
    wider = ", including broader ones" if broadened else ""
    return (
        "Hard to fill",
        f"{found} matched this role after {tries}{wider}: a rarely advertised, specialised "
        "profile usually means a small talent pool and a long search (low confidence).",
    )


def heuristic_outlook(demand: int, fresh_share: float | None, distinct_employers: int) -> Outlook:
    """Demand-side proxy (job boards show demand, not supply). Thresholds are documented in the
    README; the LLM sees this as one signal and may override it with a reason."""
    if demand >= 1000 and (fresh_share or 0) >= 0.4:
        return "Hard to fill"
    if demand >= 150 or distinct_employers >= 25:
        return "Competitive"
    return "Favourable"


# --- Assembly ---------------------------------------------------------------------------------


def common_titles(postings: list[Posting], top: int = 5) -> list[str]:
    counts = Counter(" ".join(p.title.split()) for p in postings)
    return [title for title, _ in counts.most_common(top)]


def choose_title(
    proposed: str, rationale: str, role: str | None, postings: list[Posting]
) -> tuple[str, str]:
    """Keep the model's title only if it names the requested job. The most common title in the
    data can be a different job that shares a word ('Nurse Case Manager' for 'Registered Nurse');
    advertising that would mislead the client, so fall back to the requested title."""
    proposed = proposed.strip()
    if not role or is_relevant(proposed, [role]):
        return proposed, rationale.strip()
    using = sum(1 for p in postings if is_relevant(p.title, [role]))
    if postings:
        why = (
            f"The requested title: {using} of the {len(postings)} postings analysed use it or a "
            f"close variant, while '{proposed}' describes a different job."
        )
    else:
        why = "The requested title; no matching postings were found to compare it with."
    return role, why


def lead_skills_for(
    requested: list[str], skills: list[SkillCount], with_skills: int, analysed: int
) -> tuple[list[str], str | None]:
    """Lead skills only when enough postings name skills to rank them; otherwise say why not."""
    if with_skills < MIN_POSTINGS_FOR_LEAD_SKILLS:
        if not analysed:
            return [], "Not recommended: no postings matched the role."
        if not with_skills:
            return [], "Not recommended: none of the postings analysed name a specific skill."
        return [], (
            f"Not recommended: only {with_skills} of the {analysed} postings analysed name "
            "specific skills, too few to rank them."
        )
    return pick_lead_skills(requested, skills), None


def draft_validator(evidence: list[EvidenceRow], extra_sources: list[str]):
    """Build the semantic check run on the LLM's BriefDraft. It raises ValueError (forcing a
    retry with a repair hint) only for systemic problems; isolated bad insights are dropped later."""
    keys = {row.key for row in evidence}
    sources = [row.value for row in evidence] + extra_sources

    def check(draft: BriefDraft) -> None:
        usable = [
            i
            for i in draft.insights
            if set(i.evidence_keys) & keys and not untraceable_numbers(i.finding, sources)
        ]
        if len(usable) < min(2, len(draft.insights) or 2):
            raise ValueError(
                "most insights cite unknown evidence keys or numbers not in the evidence table; "
                f"valid keys are: {', '.join(sorted(keys))}"
            )

    return check


def assemble_insights(
    draft: BriefDraft, evidence: list[EvidenceRow], extra_sources: list[str], settings: Settings
) -> tuple[list[Insight], list[str]]:
    by_key = {row.key: row for row in evidence}
    sources = [row.value for row in evidence] + extra_sources
    insights, dropped = [], []
    for item in draft.insights:
        rows = [by_key[k] for k in dict.fromkeys(item.evidence_keys) if k in by_key]
        bad = untraceable_numbers(item.finding, sources)
        if not rows or bad:
            dropped.append(item.finding)
            continue
        support = min(r.supporting_postings for r in rows)
        insights.append(
            Insight(
                dimension=item.dimension,
                finding=item.finding.strip(),
                confidence=confidence_for(support, settings),
                supporting_postings=support,
                evidence_keys=[r.key for r in rows],
                posting_ids=list(dict.fromkeys(i for r in rows for i in r.posting_ids)),
            )
        )
    return insights, dropped


def salary_band(metrics: MarketMetrics) -> SalaryBand | None:
    s = metrics.salary
    if s.disclosed < MIN_SALARIES_FOR_BAND or s.p25 is None or s.p75 is None:
        return None
    return SalaryBand(
        low=s.p25,
        high=s.p75,
        currency=s.currency or "USD",
        basis=f"Middle 50% (25th-75th percentile) of {s.disclosed} disclosed salaries, annualised",
    )


def pick_lead_skills(
    requested: list[str], skills: list[SkillCount], minimum: int = 3, limit: int = 6
) -> list[str]:
    """Keep the model's choices that exist in the counted skills, preferring skills seen in at
    least two postings (one mention is an anecdote, not a market signal); top up from counts."""
    floor = 2 if sum(1 for s in skills if s.postings >= 2) >= minimum else 1
    available = {s.skill.casefold(): s.skill for s in skills if s.postings >= floor}
    chosen = list(
        dict.fromkeys(available[s.casefold()] for s in requested if s.casefold() in available)
    )
    for s in skills:
        if len(chosen) >= minimum:
            break
        if s.skill not in chosen and s.postings >= floor:
            chosen.append(s.skill)
    return chosen[:limit]


def fallback_draft(
    request: HiringRequest,
    metrics: MarketMetrics,
    evidence: list[EvidenceRow],
    skills: list[SkillCount],
    titles: list[str],
) -> BriefDraft:
    """Template brief used when every LLM is unavailable: plain, but every number is real."""
    role = request.role or "this role"
    where = request.location or (request.country_code or "").upper() or "the selected market"
    n = metrics.relevant_postings
    sentences = [f"BriefHound analysed {n} relevant {role} postings in {where}."]
    s = metrics.salary
    if s.median is not None:
        sentences.append(
            f"Median disclosed pay is {money(s.median, s.currency or 'USD')} per year."
        )
    if skills:
        sentences.append(f"The most requested skill is {skills[0].skill}.")
    wanted = [
        "demand.relevant_postings",
        "demand.posted_last_7_days",
        "pay.median",
        "pay.disclosure",
        "competition.top5_share",
    ]
    rows = {r.key: r for r in evidence}
    picks = [rows[k] for k in wanted if k in rows] + [
        r for r in evidence if r.dimension == "skills"
    ][:2]
    insights = [
        {
            "dimension": r.dimension,
            "finding": r.value[0].upper() + r.value[1:] + ".",
            "evidence_keys": [r.key],
        }
        for r in picks
    ]
    signals = outlook_signals(metrics)
    return BriefDraft(
        summary=" ".join(sentences),
        insights=insights,
        recommended_title=titles[0] if titles else (request.role or "Unknown"),
        title_rationale="Most common title among the analysed postings.",
        lead_skills=[sk.skill for sk in skills[:5]],
        hiring_outlook=signals["heuristic_outlook"],
        outlook_reason="Rule-based estimate from demand volume, posting freshness and employer "
        "spread (narrative model unavailable).",
    )


def no_data_draft(request: HiringRequest, metrics: MarketMetrics, searches: int) -> BriefDraft:
    """The brief when nothing matched: say so plainly instead of asking a model to dress up
    zeros. The outlook is set afterwards by thin_evidence_outlook."""
    role = request.role or "matching"
    where = request.location or country_name(request.country_code)
    unmatched = metrics.filtered_irrelevant
    tries = f"{searches} search" + "es" * (searches != 1)
    returned = (
        f"The job boards returned {unmatched} postings for the searched titles, but none had a "
        "matching job title."
        if unmatched
        else "The job boards returned no postings for the searched titles."
    )
    finding = (
        f"None of the {unmatched} postings returned for the searched titles had a matching job "
        "title."
        if unmatched
        else "The job boards returned no postings for the searched titles."
    )
    return BriefDraft(
        summary=(
            f"No {role} postings were found in {where} after {tries}. {returned} Demand, pay and "
            "skills cannot be measured from this data."
        ),
        insights=[
            {
                "dimension": "demand",
                "finding": finding,
                "evidence_keys": ["demand.unmatched" if unmatched else "demand.relevant_postings"],
            }
        ],
        recommended_title=request.role or "Unknown",
        title_rationale="The requested title; no matching postings were found to compare it with.",
        lead_skills=[],
        hiring_outlook="Hard to fill",
        outlook_reason="No matching postings.",
    )


def build_brief(
    *,
    request: HiringRequest,
    request_text: str,
    draft: BriefDraft,
    insights: list[Insight],
    metrics: MarketMetrics,
    skills: list[SkillCount],
    skill_coverage: int,
    postings: list[Posting],
    notes: RunNotes,
    index: PostingIndex | None = None,
    evidence: list[EvidenceRow] | None = None,
) -> MarketBrief:
    location = request.location or country_name(request.country_code)
    pay = index.annual_pay if index else {}
    title, title_why = choose_title(
        draft.recommended_title, draft.title_rationale, request.role, postings
    )
    lead, lead_note = lead_skills_for(draft.lead_skills, skills, skill_coverage, len(postings))
    return MarketBrief(
        role=request.role or request_text,
        location=location,
        generated_at=datetime.now(UTC),
        summary=draft.summary.strip(),
        insights=insights,
        recommendations=Recommendations(
            job_title=title,
            title_rationale=title_why,
            salary_band=salary_band(metrics),
            lead_skills=lead,
            lead_skills_note=lead_note,
        ),
        hiring_outlook=draft.hiring_outlook,
        outlook_reason=draft.outlook_reason.strip(),
        top_skills=skills[:15],
        postings_with_skills=skill_coverage,
        metrics=metrics,
        run_notes=notes,
        evidence=[
            PostingRef(
                id=p.id,
                title=p.title,
                company=p.company,
                location=p.location,
                url=p.url,
                source=p.source,
                posted=p.created,
                annual_pay=pay.get(p.id),
            )
            for p in postings
        ],
        evidence_table=[
            EvidenceItem(**row.as_dict(), posting_ids=list(row.posting_ids))
            for row in evidence or []
        ],
    )
