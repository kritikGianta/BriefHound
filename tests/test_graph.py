"""End-to-end graph behaviour with fake LLM and job providers (no network).

Covers the assessment's edge cases: clear vs ambiguous requests, vague answers, niche roles with
too few postings, more than 200 postings, messy salaries and API failures, plus memory.
"""

import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from briefhound.jobs.http import ProviderError
from briefhound.schemas import IntakeAssessment, MarketBrief
from briefhound.state import checkpoint_serde
from tests.conftest import run_config
from tests.fakes import FakeProvider, FakeRouter, make_posting, unavailable


def analyst_postings(count: int):
    def postings_for(query, page):
        start = (page - 1) * 50
        return [
            make_posting(
                i,
                description="SQL, Postgres and Python" if i % 2 else "SQL and Excel dashboards",
                salary=(1_000_000, 1_400_000) if i % 3 == 0 else None,
            )
            for i in range(start, min(start + 50, count))
        ]

    return postings_for


def test_clear_request_skips_clarify_and_produces_brief(make_graph):
    router = FakeRouter()
    graph, _ = make_graph(
        router=router, providers=[FakeProvider(postings_for=analyst_postings(60))]
    )
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config())

    assert not graph.get_state(run_config()).interrupts
    assert state.get("clarifications", []) == []
    brief: MarketBrief = state["brief"]
    assert brief.metrics.relevant_postings == 60
    assert brief.hiring_outlook in {"Favourable", "Competitive", "Hard to fill"}
    assert brief.insights and all(i.confidence in {"High", "Medium", "Low"} for i in brief.insights)
    assert brief.recommendations.salary_band is not None
    assert brief.recommendations.salary_band.currency == "INR"
    assert state["brief_markdown"].startswith("# Talent Market Brief: Data Analyst")
    assert MarketBrief.model_validate_json(brief.model_dump_json()) == brief
    assert router.calls.count("IntakeAssessment") == 1


def test_ambiguous_request_pauses_and_resumes_on_same_thread(make_graph):
    graph, _ = make_graph(
        providers=[
            FakeProvider(
                postings_for=lambda q, p: (
                    [
                        make_posting(i, "Software Engineer", description="Python, AWS")
                        for i in range(30)
                    ]
                    if p == 1
                    else []
                )
            )
        ]
    )
    cfg = run_config("amb")
    graph.invoke({"request_text": "Engineer, Texas"}, cfg)

    snapshot = graph.get_state(cfg)
    assert snapshot.next == ("clarify",)
    payload = snapshot.interrupts[0].value
    assert 1 <= len(payload["questions"]) <= 3
    assert payload["round"] == 1

    state = graph.invoke(Command(resume="Software engineer, Austin"), cfg)
    assert state["request"].role == "Software Engineer"
    notes = state["brief"].run_notes
    assert notes.clarifications[0].answer == "Software engineer, Austin"
    assert notes.clarifications[0].questions == payload["questions"]


def test_paused_run_survives_process_restart_with_sqlite(make_graph, tmp_path):
    db = tmp_path / "checkpoints.sqlite"
    providers = [
        FakeProvider(
            postings_for=lambda q, p: (
                [make_posting(i, "Software Engineer") for i in range(20)] if p == 1 else []
            )
        )
    ]
    cfg = run_config("restart")
    first, _ = make_graph(
        providers=providers,
        checkpointer=SqliteSaver(
            sqlite3.connect(db, check_same_thread=False), serde=checkpoint_serde()
        ),
    )
    first.invoke({"request_text": "Engineer, Texas"}, cfg)

    second, _ = make_graph(
        providers=providers,
        checkpointer=SqliteSaver(
            sqlite3.connect(db, check_same_thread=False), serde=checkpoint_serde()
        ),
    )
    assert second.get_state(cfg).interrupts
    state = second.invoke(Command(resume="Software engineer in Austin"), cfg)
    assert state["brief"] is not None


def test_vague_answers_stop_after_max_rounds_with_assumptions(make_graph):
    def stubborn_intake(messages):
        text = " ".join(m.content for m in messages)
        assert "Clarification rounds remaining" in text
        # The model keeps saying "unclear"; the graph must still terminate.
        return IntakeAssessment.model_validate(
            {
                "request": {"role": "Engineer", "location": "Texas", "country_code": "us"},
                "is_clear": False,
                "questions": ["Which kind of engineer?"],
            }
        )

    graph, _ = make_graph(
        router=FakeRouter(intake=stubborn_intake),
        providers=[
            FakeProvider(
                postings_for=lambda q, p: (
                    [make_posting(i, "Engineer") for i in range(15)] if p == 1 else []
                )
            )
        ],
    )
    cfg = run_config("vague")
    graph.invoke({"request_text": "Engineer, Texas"}, cfg)
    graph.invoke(Command(resume="not sure"), cfg)
    assert graph.get_state(cfg).interrupts  # second (last) round
    state = graph.invoke(Command(resume="whatever"), cfg)

    assert not graph.get_state(cfg).interrupts
    assert len(state["clarifications"]) == 2
    assert any("clarification round" in a for a in state["assumptions"])
    assert state["brief"].run_notes.assumptions == state["assumptions"]


def test_niche_role_broadens_twice_then_reports_thin_evidence(make_graph):
    provider = FakeProvider(
        postings_for=lambda q, p: (
            [
                make_posting(i, "Underwater Welder", description="Commercial diving certification")
                for i in range(3)
            ]
            if p == 1
            else []
        )
    )
    graph, _ = make_graph(providers=[provider])
    state = graph.invoke({"request_text": "Underwater Welder, Bangalore"}, run_config("niche"))

    attempts = state["search_attempts"]
    assert len(attempts) == 3  # first search + 2 broadened retries, then stop
    assert attempts[1].plan.max_days_old > attempts[0].plan.max_days_old
    assert attempts[2].plan.location == ""  # final retry searches the whole country
    brief = state["brief"]
    assert brief.metrics.relevant_postings == 3
    assert brief.run_notes.broadened is True
    assert all(i.confidence == "Low" for i in brief.insights)
    assert any("Thin evidence" in c for c in brief.run_notes.caveats)
    assert brief.recommendations.salary_band is None


def test_large_dataset_is_batched_and_skill_counts_merge_exactly(make_graph):
    from briefhound.schemas import SearchPlan

    def two_title_plan(messages):
        return SearchPlan(
            title_variants=["Data Analyst", "Business Data Analyst"],
            location="Bangalore",
            country_code="in",
            max_days_old=30,
            target_postings=300,
            rationale="r",
        )

    def by_title(query, page):
        base, count = (0, 200) if query.title == "Data Analyst" else (200, 50)
        start = (page - 1) * 50
        return [
            make_posting(
                base + i, description="SQL, Postgres and Python" if i % 2 else "SQL and Excel"
            )
            for i in range(start, min(start + 50, count))
        ]

    router = FakeRouter(plan=two_title_plan)
    graph, _ = make_graph(router=router, providers=[FakeProvider(postings_for=by_title)])
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("big"))

    assert len(state["batch_results"]) == 5
    assert router.calls.count("SkillExtraction") == 5
    skills = {s.skill: s.postings for s in state["skills"]}
    assert skills["SQL"] == 250  # every posting, counted once each
    assert skills["PostgreSQL"] == 125  # "Postgres" merged into its canonical name
    assert skills["Excel"] == 125
    assert state["brief"].run_notes.postings_analysed == 250


def test_messy_salaries_are_normalised_and_estimates_excluded(make_graph):
    postings = [
        make_posting(1, salary=(1_200_000, 1_800_000)),  # annual INR
        make_posting(2, salary=(100_000, 120_000), period="month"),  # monthly INR
        make_posting(3, salary=(900_000, 1_100_000), estimate=True),  # predicted: excluded
        make_posting(4, salary=(25, 30), currency="USD"),  # hourly USD, converted to INR
        *[make_posting(i) for i in range(5, 15)],  # no salary
    ]
    graph, _ = make_graph(
        providers=[FakeProvider(postings_for=lambda q, p: postings if p == 1 else [])]
    )
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("pay"))
    salary = state["metrics"].salary
    assert salary.disclosed == 3
    assert salary.estimates_excluded == 1
    assert salary.converted_periods == {"month": 1, "hour": 1}
    assert salary.currency_converted_from == {"USD": 1}
    assert salary.currency == "INR"
    assert salary.disclosed_share == round(3 / 14, 3)


def test_provider_failures_fall_back_and_never_crash(make_graph):
    failing = FakeProvider(
        "adzuna", errors=[ProviderError("adzuna", "rate_limit", "HTTP 429")] * 10
    )
    backup = FakeProvider(
        "jooble",
        postings_for=lambda q, p: (
            [make_posting(i, source="jooble") for i in range(20)] if p == 1 else []
        ),
    )
    graph, _ = make_graph(providers=[failing, backup])
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("fail"))
    assert state["brief"].run_notes.providers_used == ["jooble"]
    assert any("429" in e for e in state["search_attempts"][0].errors)


def test_all_providers_down_still_returns_an_honest_brief(make_graph):
    down = FakeProvider(errors=[ProviderError("adzuna", "server", "HTTP 500")] * 50)
    graph, _ = make_graph(providers=[down])
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("down"))
    brief = state["brief"]
    assert brief.metrics.relevant_postings == 0
    assert len(state["search_attempts"]) == 3
    assert any("Thin evidence" in c for c in brief.run_notes.caveats)


def test_all_llms_down_uses_deterministic_fallbacks(make_graph):
    router = FakeRouter(
        intake=unavailable,
        plan=unavailable,
        skills=unavailable,
        brief=unavailable,
        tools=unavailable,
    )
    graph, _ = make_graph(
        router=router, providers=[FakeProvider(postings_for=analyst_postings(40))]
    )
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("nollm"))
    brief = state["brief"]
    assert brief.metrics.relevant_postings == 40
    assert brief.insights
    assert {s.skill for s in brief.top_skills} >= {"SQL", "PostgreSQL", "Python"}
    assert any("templates" in c for c in brief.run_notes.caveats)
    assert state["search_attempts"][0].llm_planned is False


def test_hallucinated_numbers_are_dropped_from_insights(make_graph):
    from briefhound.schemas import BriefDraft, InsightDraft

    def brief_with_made_up_number(messages):
        return BriefDraft(
            summary="ok",
            recommended_title="Data Analyst",
            title_rationale="r",
            lead_skills=["SQL"],
            hiring_outlook="Competitive",
            outlook_reason="r",
            insights=[
                InsightDraft(
                    dimension="demand",
                    finding="60 relevant postings analysed.",
                    evidence_keys=["demand.relevant_postings"],
                ),
                InsightDraft(
                    dimension="demand",
                    finding="Demand grew 4,317 percent.",
                    evidence_keys=["demand.relevant_postings"],
                ),
                InsightDraft(
                    dimension="skills", finding="SQL is everywhere.", evidence_keys=["skill.sql"]
                ),
            ],
        )

    graph, _ = make_graph(
        router=FakeRouter(brief=brief_with_made_up_number),
        providers=[FakeProvider(postings_for=analyst_postings(60))],
    )
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("halluc"))
    findings = [i.finding for i in state["brief"].insights]
    assert "Demand grew 4,317 percent." not in findings
    assert "60 relevant postings analysed." in findings


def test_store_remembers_currency_across_runs(make_graph):
    from langgraph.store.memory import InMemoryStore

    store = InMemoryStore()
    providers = [FakeProvider(postings_for=analyst_postings(30))]
    graph, _ = make_graph(providers=providers, store=store)
    first = graph.invoke(
        {"request_text": "Data Analyst, Bangalore in EUR"}, run_config("m1", "alice")
    )
    assert first["metrics"].salary.currency == "EUR"

    second = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("m2", "alice"))
    assert second["preferences"]["currency"] == "EUR"
    assert second["metrics"].salary.currency == "EUR"

    other = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("m3", "bob"))
    assert other["metrics"].salary.currency == "INR"


def test_plan_review_pauses_once_and_runs_the_edited_plan(make_graph):
    graph, _ = make_graph(providers=[FakeProvider(postings_for=analyst_postings(60))])
    cfg = run_config("review")
    graph.invoke({"request_text": "Data Analyst, Bangalore", "review_plan": True}, cfg)

    snapshot = graph.get_state(cfg)
    assert snapshot.next == ("review_plan",)
    payload = snapshot.interrupts[0].value
    assert payload["kind"] == "plan_review"
    assert payload["plan"]["title_variants"] == ["Data Analyst"]
    assert payload["plan"]["country"] == "India"

    state = graph.invoke(
        Command(resume={"title_variants": ["Data Analyst", "BI Analyst"], "max_days_old": 14}),
        cfg,
    )
    plan = state["search_attempts"][0].plan
    assert plan.title_variants == ["Data Analyst", "BI Analyst"] and plan.max_days_old == 14
    review = state["brief"].run_notes.plan_review
    assert review.approved_as_proposed is False
    assert review.changes == [
        "Titles: Data Analyst -> Data Analyst, BI Analyst",
        "Posted within: 30 -> 14 days",
    ]
    assert "edited by the user" in state["brief_markdown"]


def test_plan_review_is_asked_once_even_when_the_search_broadens(make_graph):
    provider = FakeProvider(
        postings_for=lambda q, p: (
            [make_posting(i, "Underwater Welder") for i in range(3)] if p == 1 else []
        )
    )
    graph, _ = make_graph(providers=[provider])
    cfg = run_config("review-niche")
    graph.invoke({"request_text": "Underwater Welder, Bangalore", "review_plan": True}, cfg)
    state = graph.invoke(Command(resume="approve"), cfg)

    assert not graph.get_state(cfg).interrupts
    assert len(state["search_attempts"]) == 3
    assert state["brief"].run_notes.plan_review.approved_as_proposed is True


def test_plan_review_is_skipped_unless_requested(make_graph):
    graph, _ = make_graph(providers=[FakeProvider(postings_for=analyst_postings(30))])
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("no-review"))
    assert state["brief"].run_notes.plan_review is None


def test_every_insight_links_to_the_postings_it_counts(make_graph):
    graph, _ = make_graph(providers=[FakeProvider(postings_for=analyst_postings(60))])
    state = graph.invoke({"request_text": "Data Analyst, Bangalore"}, run_config("trace"))
    brief: MarketBrief = state["brief"]
    listed = {ref.id for ref in brief.evidence}

    assert brief.insights
    for insight in brief.insights:
        assert insight.posting_ids, insight.finding
        assert set(insight.posting_ids) <= listed

    # Pay figures count exactly the postings that disclose pay, and each carries its salary.
    paid = [ref for ref in brief.evidence if ref.annual_pay is not None]
    assert len(paid) == brief.metrics.salary.disclosed == 20
    assert all(ref.annual_pay == 1_200_000 for ref in paid)
    index = state["posting_index"]
    assert sorted(index.groups["pay_disclosed"]) == sorted(ref.id for ref in paid)
    # Skill lists match the counted skills, once per posting.
    for skill in brief.top_skills:
        assert len(index.skills[skill.skill]) == skill.postings
    assert len(index.groups["with_skills"]) == brief.postings_with_skills
    assert len(index.groups["last_7_days"]) == brief.metrics.recency.within_7_days
    # The brief carries the evidence table, each row with its own postings, so an insight that
    # cites two figures can show each figure's postings separately.
    table = {row.key: row for row in brief.evidence_table}
    assert len(table["pay.median"].posting_ids) == table["pay.median"].supporting_postings == 20
    for insight in brief.insights:
        cited = [i for key in insight.evidence_keys for i in table[key].posting_ids]
        assert set(insight.posting_ids) == set(cited)
