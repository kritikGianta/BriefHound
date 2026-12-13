import pytest

from briefhound.briefing import (
    build_evidence,
    choose_title,
    confidence_for,
    estimated_demand,
    fallback_draft,
    heuristic_outlook,
    lead_skills_for,
    outlook_signals,
    salary_band,
    thin_evidence_outlook,
    untraceable_numbers,
)
from briefhound.config import Settings
from briefhound.schemas import (
    EmployerCount,
    HiringRequest,
    MarketMetrics,
    RecencyStats,
    SalaryStats,
    SkillCount,
)


def metrics(disclosed: int = 12) -> MarketMetrics:
    return MarketMetrics(
        postings_fetched=130,
        duplicates_removed=10,
        relevant_postings=100,
        total_available=480,
        recency=RecencyStats(within_7_days=40, within_30_days=50, older=5, unknown=5),
        top_employers=[
            EmployerCount(name="Acme", postings=9),
            EmployerCount(name="Globex", postings=4),
        ],
        distinct_employers=60,
        postings_with_employer=95,
        top5_employer_share=0.2,
        salary=SalaryStats(
            currency="INR",
            postings_considered=100,
            disclosed=disclosed,
            disclosed_share=disclosed / 100,
            p25=800_000,
            median=1_000_000,
            p75=1_400_000,
            minimum=500_000,
            maximum=2_500_000,
        ),
    )


SKILLS = [
    SkillCount(skill="SQL", postings=70, share=0.7),
    SkillCount(skill="Python", postings=40, share=0.4),
]


def test_evidence_rows_carry_exact_numbers_and_support():
    rows = {r.key: r for r in build_evidence(metrics(), SKILLS, 100, 80)}
    assert rows["demand.relevant_postings"].supporting_postings == 100
    assert rows["demand.market_size"].value.startswith("480 matching")
    assert "40 of 95 dated postings (42%)" in rows["demand.posted_last_7_days"].value
    assert rows["pay.median"].value == "median disclosed pay is INR 1,000,000 per year"
    assert rows["pay.median"].supporting_postings == 12
    assert rows["skill.sql"].value == "SQL is requested in 70 of 80 postings that name skills (88%)"
    assert rows["skill.sql"].supporting_postings == 80
    assert rows["skills.coverage"].value.startswith("80 of 100 postings (80%)")


@pytest.mark.parametrize(
    ("support", "expected"), [(25, "High"), (24, "Medium"), (10, "Medium"), (9, "Low"), (0, "Low")]
)
def test_confidence_thresholds(support, expected):
    assert confidence_for(support, Settings(_env_file=None)) == expected


def test_untraceable_numbers():
    sources = ["median disclosed pay is INR 1,000,000 per year", "SQL in 70 of 100 postings (70%)"]
    assert untraceable_numbers("Median pay is INR 1,000,000; SQL appears in 70%.", sources) == []
    assert untraceable_numbers("Pay is about 1M and 70 of 100 ask for SQL.", sources) == []
    assert untraceable_numbers("Top 5 employers in 2026", sources) == []
    assert untraceable_numbers("Salaries rose 37% to INR 1,250,000", sources) == ["37", "1,250,000"]


def test_salary_band_needs_three_disclosed_salaries():
    band = salary_band(metrics())
    assert (band.low, band.high, band.currency) == (800_000, 1_400_000, "INR")
    assert "12 disclosed" in band.basis
    assert salary_band(metrics(disclosed=2)) is None


def test_heuristic_outlook_rules():
    assert heuristic_outlook(2000, 0.5, 100) == "Hard to fill"
    assert heuristic_outlook(300, 0.1, 10) == "Competitive"
    assert heuristic_outlook(40, 0.2, 30) == "Competitive"
    assert heuristic_outlook(40, 0.2, 10) == "Favourable"


def test_fallback_draft_only_uses_evidence():
    m = metrics()
    evidence = build_evidence(m, SKILLS, 100, 80)
    draft = fallback_draft(
        HiringRequest(role="Data Analyst", location="Bangalore"),
        m,
        evidence,
        SKILLS,
        ["Data Analyst"],
    )
    sources = [r.value for r in evidence]
    assert all(not untraceable_numbers(i.finding, sources) for i in draft.insights)
    assert draft.hiring_outlook == "Competitive"
    assert draft.lead_skills == ["SQL", "Python"]


def test_evidence_rows_carry_posting_ids_but_never_send_them_to_the_model():
    from briefhound.schemas import PostingIndex

    index = PostingIndex(
        groups={"all": ["a", "b", "c"], "pay_disclosed": ["a"], "with_skills": ["a", "b"]},
        skills={"SQL": ["a", "b"], "Python": ["b"]},
    )
    rows = {r.key: r for r in build_evidence(metrics(), SKILLS, 100, 80, index)}
    assert rows["demand.relevant_postings"].posting_ids == ("a", "b", "c")
    assert rows["pay.median"].posting_ids == ("a",)
    assert rows["skill.sql"].posting_ids == ("a", "b")
    assert rows["skills.coverage"].posting_ids == ("a", "b")
    assert "posting_ids" not in rows["skill.sql"].as_dict()


def test_skill_evidence_keys_keep_symbols_apart():
    skills = [
        SkillCount(skill="C", postings=3, share=0.3),
        SkillCount(skill="C++", postings=2, share=0.2),
        SkillCount(skill="C#", postings=1, share=0.1),
    ]
    keys = [r.key for r in build_evidence(metrics(), skills, 10, 10) if r.dimension == "skills"]
    assert keys == ["skills.coverage", "skill.c", "skill.cpp", "skill.csharp"]


def test_recommended_title_must_name_the_requested_job():
    from tests.fakes import make_posting

    postings = [make_posting(i, "Registered Nurse") for i in range(3)] + [
        make_posting(9, "Nurse Case Manager")
    ]
    kept = choose_title("Senior Registered Nurse", " Most common. ", "Registered Nurse", postings)
    assert kept == ("Senior Registered Nurse", "Most common.")
    title, why = choose_title("Nurse Case Manager", "Common.", "Registered Nurse", postings)
    assert title == "Registered Nurse"
    assert why == (
        "The requested title: 3 of the 4 postings analysed use it or a close variant, while "
        "'Nurse Case Manager' describes a different job."
    )


def test_lead_skills_need_enough_postings_that_name_skills():
    assert lead_skills_for(["SQL"], SKILLS, with_skills=80, analysed=100) == (
        ["SQL", "Python"],
        None,
    )
    assert lead_skills_for(["SQL"], SKILLS, with_skills=4, analysed=100) == (
        [],
        "Not recommended: only 4 of the 100 postings analysed name specific skills, too few to "
        "rank them.",
    )
    assert lead_skills_for([], [], 0, 30)[1] == (
        "Not recommended: none of the postings analysed name a specific skill."
    )
    assert lead_skills_for([], [], 0, 0)[1] == "Not recommended: no postings matched the role."


def test_thin_evidence_decides_the_outlook_and_says_so():
    assert thin_evidence_outlook(10, 1, False, 10) is None
    assert thin_evidence_outlook(1, 1, False, 10) == (
        "Hard to fill",
        "Only 1 posting matched this role after 1 search: a rarely advertised, specialised "
        "profile usually means a small talent pool and a long search (low confidence).",
    )
    outlook, reason = thin_evidence_outlook(0, 3, True, 10)
    assert outlook == "Hard to fill"
    assert reason.startswith("No postings matched this role after 3 searches, including broader")


def test_job_board_totals_are_scaled_by_the_share_that_was_relevant():
    m = metrics()
    assert estimated_demand(m) == 480  # every fetched posting was relevant
    m = m.model_copy(update={"filtered_irrelevant": 100})
    assert estimated_demand(m) == 240  # half were off-topic, so half the board total
    none = m.model_copy(update={"relevant_postings": 0, "filtered_irrelevant": 243})
    assert estimated_demand(none) == 0
    signals = outlook_signals(none, min_relevant=10)
    assert signals["thin_evidence"] is True and signals["heuristic_outlook"] == "Hard to fill"


def test_no_matching_postings_leave_no_misleading_evidence_rows():
    m = metrics().model_copy(update={"relevant_postings": 0, "filtered_irrelevant": 243})
    rows = build_evidence(m, [], 0, 0)
    assert [(r.key, r.value) for r in rows] == [
        ("demand.relevant_postings", "0 relevant postings analysed"),
        (
            "demand.unmatched",
            "none of the 243 postings returned for the searched titles had a matching job title",
        ),
    ]
