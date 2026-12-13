import pytest
from pydantic import ValidationError

from briefhound.schemas import BriefDraft, HiringRequest, IntakeAssessment, SearchPlan


def test_hiring_request_normalises_codes_and_blanks():
    r = HiringRequest(
        role="  Data Analyst ", location="", country_code="IN", currency="inr", work_mode="On-site"
    )
    assert r.role == "Data Analyst"
    assert r.location is None
    assert r.country_code == "in"
    assert r.currency == "INR"
    assert r.work_mode == "onsite"


def test_hiring_request_capitalises_all_lowercase_role_and_location():
    r = HiringRequest(role="software engineer intern", location="bengaluru")
    assert (r.role, r.location) == ("Software Engineer Intern", "Bengaluru")
    kept = HiringRequest(role="iOS Developer", location="New York")
    assert (kept.role, kept.location) == ("iOS Developer", "New York")


def test_hiring_request_drops_invalid_codes():
    r = HiringRequest(country_code="India", currency="rupees")
    assert r.country_code is None
    assert r.currency is None


def test_hiring_request_label():
    r = HiringRequest(role="Data Analyst", seniority="Senior", location="Bangalore")
    assert r.label() == "Senior Data Analyst, Bangalore"


def test_intake_questions_trimmed_to_three_and_deduped():
    a = IntakeAssessment(
        request=HiringRequest(role="Engineer"),
        is_clear=False,
        questions=["Which discipline?", "which discipline?", "City?", "Seniority?", "Remote?"],
    )
    assert a.questions == ["Which discipline?", "City?", "Seniority?"]


def test_search_plan_clamps_ranges():
    p = SearchPlan(
        title_variants=["Data Analyst", "data analyst", "BI Analyst"],
        location=None,
        country_code="IN",
        max_days_old=365,
        target_postings=5,
        rationale="x",
    )
    assert p.title_variants == ["Data Analyst", "BI Analyst"]
    assert p.location == ""
    assert p.country_code == "in"
    assert p.max_days_old == 90
    assert p.target_postings == 20


@pytest.mark.parametrize("bad", [{"title_variants": []}, {"country_code": "India"}])
def test_search_plan_rejects_unusable_values(bad):
    base = dict(
        title_variants=["A"],
        location="",
        country_code="us",
        max_days_old=30,
        target_postings=100,
        rationale="x",
    )
    with pytest.raises(ValidationError):
        SearchPlan(**{**base, **bad})


def test_brief_draft_rejects_unknown_outlook():
    with pytest.raises(ValidationError):
        BriefDraft(
            summary="s",
            insights=[],
            recommended_title="t",
            title_rationale="r",
            lead_skills=["SQL"],
            hiring_outlook="Easy",
            outlook_reason="r",
        )


def test_plan_review_answers_approve_edit_or_fall_back():
    from briefhound.nodes import apply_plan_review
    from briefhound.schemas import SearchPlan

    plan = SearchPlan(
        title_variants=["Data Analyst"],
        location="Pune",
        country_code="in",
        max_days_old=30,
        target_postings=100,
        rationale="r",
    )
    for answer in (True, None, "approve", "Looks good!", {"approve": True}):
        same, review = apply_plan_review(plan, answer)
        assert same == plan and review.approved_as_proposed and not review.changes

    edited, review = apply_plan_review(plan, "Data Analyst, MIS Analyst")
    assert edited.title_variants == ["Data Analyst", "MIS Analyst"]
    assert review.changes == ["Titles: Data Analyst -> Data Analyst, MIS Analyst"]

    edited, review = apply_plan_review(plan, {"location": "", "max_days_old": 500})
    assert edited.location == "" and edited.max_days_old == 90  # clamped by SearchPlan
    assert review.changes == ["Location: Pune -> whole country", "Posted within: 30 -> 90 days"]

    kept, review = apply_plan_review(plan, {"title_variants": []})
    assert kept == plan and review.approved_as_proposed and review.note

    edited, review = apply_plan_review(plan, {"exclude_terms": ["Data Entry", "data entry"]})
    assert edited.exclude_terms == ["data entry"]
    assert review.changes == ["Left out titles with: none -> data entry"]


def test_plan_exclusions_are_normalised():
    base = dict(
        title_variants=["Registered Nurse"],
        location="",
        country_code="gb",
        max_days_old=30,
        target_postings=100,
        rationale="r",
    )
    assert SearchPlan(**base).exclude_terms == []
    assert SearchPlan(**base, exclude_terms=None).exclude_terms == []
    plan = SearchPlan(**base, exclude_terms=" Veterinary,DENTAL ,  dental,, student  nurse")
    assert plan.exclude_terms == ["veterinary", "dental", "student nurse"]
    assert len(SearchPlan(**base, exclude_terms=[f"w{i}" for i in range(12)]).exclude_terms) == 8


def test_clarify_answers_are_recorded_without_the_option_hints():
    from briefhound.nodes import normalise_answer

    questions = ["Which engineer? [Software, Civil]", "Which city?"]
    assert normalise_answer(["Software", "Austin"], questions) == (
        "Which engineer? -> Software; Which city? -> Austin"
    )
    assert normalise_answer(["", ""], questions) == "No preference"
