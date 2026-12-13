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
