"""Prompt builders. Each returns a message list for one node; no prompt asks the model to compute
numbers, because every statistic is calculated in Python and passed in as evidence."""

import json
from datetime import date

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from briefhound.schemas import ClarificationRound, HiringRequest, Posting, SearchAttempt, SearchPlan

INTAKE_SYSTEM = """You are the intake step of a talent-market research agent used by customer \
success managers at a recruitment advertising company. Parse a hiring request into structured \
fields and decide whether it is specific enough to research with a job-board search.

Decide is_clear:
- The role must be a specific occupation. A bare family word such as "Engineer", "Manager", \
"Analyst", "Consultant", "Designer" or "Specialist" is NOT specific: it could mean very different \
jobs (software vs civil vs mechanical engineer). "Data Analyst", "Civil Engineer", "Registered \
Nurse" are specific.
- The location must be a searchable place. A city ("Bangalore", "Austin, TX") is clear. A bare \
US state or large region ("Texas", "California") is ambiguous: it could mean the whole state or \
one city, so ask unless the user already said which. A country ("India") is clear when the user \
clearly wants the whole country.
- Seniority, work mode and currency are optional. Do not ask about them; record any default you \
assume in assumptions instead.

When is_clear is false, ask 1 to 3 short questions, only about what blocks the search, each with \
2-4 concrete example answers in brackets. Never ask about something already answered.

Clarification answers are authoritative: merge them into the fields. If an answer is vague \
("any", "not sure", "whatever"), choose the most common interpretation, set is_clear to true and \
record that choice in assumptions instead of asking the same question again.

Always set country_code (ISO 3166-1 alpha-2, lowercase) when the location implies a country \
(Bangalore -> in, Texas -> us, London -> gb). Set currency only if the user asked for one."""

PLAN_SYSTEM = """You plan job-board searches for a talent-market research agent. Produce a search \
plan for the hiring request.

- title_variants: the role exactly as requested first, then up to 4 alternative titles employers \
commonly use for the same job (e.g. "Data Analyst" -> "Business Data Analyst", "BI Analyst", \
"Analytics Analyst"). Never drift into a different occupation. Include seniority in titles only \
if the user asked for a seniority.
- location: the city or region to search; empty string searches the whole country.
- country_code: ISO 3166-1 alpha-2, lowercase.
- max_days_old: 30 unless told otherwise. target_postings: 100 to 200.
- exclude_terms: up to 8 lowercase words or short phrases that, in a posting title, mean a \
DIFFERENT job that the search words will also pull in. Think of jobs that share the role's main \
word: "Registered Nurse" -> ["veterinary", "dental", "nursery", "student", "assistant"]; \
"Software Engineer" -> ["civil", "mechanical", "electrical", "sales"]; "Data Analyst" -> \
["data entry"]. Never include a word from the requested role or its title variants. Use an empty \
list when the role is unambiguous. Never seniority or contract words ("senior", "principal", \
"lead", "intern", "contract"): they change the level of a job, not the job.
- rationale: one sentence."""

BROADEN_ADDENDUM = """
This is broadening attempt {attempt} of {max_retries}: earlier searches found too few relevant \
postings (see history). Make the search wider while staying on the same occupation: keep the \
earlier titles and add broader or more common ones, widen the location (city -> metro area or \
state -> whole country with an empty location), and raise max_days_old (up to 90). Keep the \
earlier exclude_terms."""

FETCH_SYSTEM = """You gather job postings for a talent-market research agent by calling the \
search_jobs tool. Execute the search plan: call search_jobs once per title variant (at most {max_calls} \
calls in total), all in this single turn, using the plan's location, country code and \
max_days_old. Use max_results of 50 for the first title and 25-50 for the others, keeping the \
total close to the plan's target. Do not answer with text; only call the tool."""

SKILLS_SYSTEM = """You extract skill requirements from job postings for a labour-market analysis.

For each posting id given, list the skills the posting asks for:
- concrete technical skills, tools, platforms, programming languages, methods and certifications;
- at most 3 soft skills, only if explicitly requested;
- use standard canonical names ("PostgreSQL" not "Postgres", "JavaScript" not "JS", "Power BI");
- only skills actually present in the text; never infer from the job title alone;
- no generic phrases ("experience", "teamwork", "degree").
Return one entry for every posting id, with an empty list if no skills are mentioned."""

BRIEF_SYSTEM = """You write talent-market briefs that a customer success manager hands to a \
client. You are given an evidence table computed from real job postings. Every number you write \
must be copied from the evidence table, written exactly as it appears there. Never compute, \
estimate or invent numbers, and never mention data that is not in the table.

Write:
- summary: 2-3 sentences on the market for this role and location, specific and plain.
- insights: 4-7 findings covering demand, compensation, skills and competition. Each finding is \
one specific sentence quoting numbers from the evidence, with evidence_keys listing the table \
keys it relies on. Skip a dimension if the evidence for it is empty.
- recommended_title: the job title to advertise for the requested role, chosen from titles seen \
in the data. It must name the same job as the request: never a different job or specialism that \
merely shares a word with it (for "Registered Nurse", not "Nurse Case Manager"). When unsure, use \
the requested title.
- title_rationale: one sentence.
- lead_skills: 3-8 skills from the skills table to lead the job description with.
- hiring_outlook: exactly one of Favourable, Competitive, Hard to fill:
  * Favourable: modest demand relative to the market, many candidates likely, standard pay works.
  * Competitive: many employers chasing the same profile; pay and ad quality matter.
  * Hard to fill: high or fast-growing demand for a scarce or specialised profile; expect long \
time-to-hire or premium pay.
  Use the outlook signals provided. Job-board data shows demand, not candidate supply, so reason \
from demand volume, freshness, employer spread and pay.
- outlook_reason: one line citing the signals.
If evidence is thin (few postings, thin_evidence true in the signals), say so plainly in the \
summary instead of overstating, and use the heuristic outlook."""


def _qa_block(rounds: list[ClarificationRound]) -> str:
    if not rounds:
        return "none"
    lines = []
    for i, r in enumerate(rounds, 1):
        lines.append(f"Round {i} questions: " + " | ".join(r.questions))
        lines.append(f"Round {i} answer: {r.answer}")
    return "\n".join(lines)


def intake_messages(
    request_text: str,
    rounds: list[ClarificationRound],
    preferences: dict[str, str],
    max_rounds: int,
) -> list[BaseMessage]:
    remaining = max_rounds - len(rounds)
    prefs = ", ".join(f"{k}={v}" for k, v in preferences.items()) or "none"
    body = (
        f"Hiring request: {request_text}\n\n"
        f"Clarification so far:\n{_qa_block(rounds)}\n\n"
        f"Saved user preferences (use as defaults, do not ask about them): {prefs}\n"
        f"Clarification rounds remaining: {remaining}. "
        + (
            "No rounds remain: you must set is_clear to true and record assumptions."
            if remaining <= 0
            else ""
        )
    )
    return [SystemMessage(INTAKE_SYSTEM), HumanMessage(body)]


def plan_messages(
    request: HiringRequest, attempts: list[SearchAttempt], max_retries: int
) -> list[BaseMessage]:
    system = PLAN_SYSTEM
    if attempts:
        system += BROADEN_ADDENDUM.format(attempt=len(attempts), max_retries=max_retries)
    history = [
        {
            "titles": a.plan.title_variants,
            "location": a.plan.location or "(whole country)",
            "max_days_old": a.plan.max_days_old,
            "exclude_terms": a.plan.exclude_terms,
            "relevant_postings_found": a.relevant_total,
        }
        for a in attempts
    ]
    body = (
        f"Request: {request.model_dump_json(exclude_none=True)}\n"
        f"Today: {date.today().isoformat()}\n"
        f"Search history: {json.dumps(history) if history else 'none'}"
    )
    return [SystemMessage(system), HumanMessage(body)]


def fetch_messages(plan: SearchPlan, max_calls: int) -> list[BaseMessage]:
    return [
        SystemMessage(FETCH_SYSTEM.format(max_calls=max_calls)),
        HumanMessage(f"Search plan: {plan.model_dump_json()}"),
    ]


def skills_messages(postings: list[Posting], role: str, chars: int = 700) -> list[BaseMessage]:
    rows = [
        json.dumps(
            {"id": p.id, "title": p.title, "text": p.description[:chars]}, ensure_ascii=False
        )
        for p in postings
    ]
    body = f"Role being analysed: {role}\nPostings (one JSON object per line):\n" + "\n".join(rows)
    return [SystemMessage(SKILLS_SYSTEM), HumanMessage(body)]


def brief_messages(
    request_label: str,
    evidence: list[dict],
    outlook_signals: dict,
    sample_titles: list[str],
    caveats: list[str],
) -> list[BaseMessage]:
    table = "\n".join(
        f"- {row['key']}: {row['value']} (based on {row['supporting_postings']} postings)"
        for row in evidence
    )
    body = (
        f"Request: {request_label}\n\n"
        f"Evidence table:\n{table}\n\n"
        f"Outlook signals: {json.dumps(outlook_signals)}\n"
        f"Most common posting titles: {', '.join(sample_titles) or 'n/a'}\n"
        f"Data caveats: {'; '.join(caveats) or 'none'}"
    )
    return [SystemMessage(BRIEF_SYSTEM), HumanMessage(body)]
