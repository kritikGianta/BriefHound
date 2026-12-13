from datetime import UTC, datetime, timedelta

from briefhound.analytics import (
    compute_market_metrics,
    dedupe,
    employer_counts,
    excluded_term,
    filter_relevant,
    is_relevant,
    recency_stats,
)
from briefhound.jobs.fx import FxRates
from briefhound.schemas import SearchAttempt, SearchPlan
from tests.fakes import make_posting


def test_dedupe_by_id_and_normalised_title_company_city():
    a = make_posting(1, "Senior Data Analyst", company="Acme Pvt Ltd")
    same_id = make_posting(1, "Senior Data Analyst", company="Acme Pvt Ltd")
    same_job = make_posting(
        2, "Data Analyst (Senior)", company="ACME Private Limited", salary=(1_000_000, 1_200_000)
    )
    other = make_posting(3, "Data Analyst", company="Globex")
    unique, removed = dedupe([a, same_id, same_job, other])
    assert removed == 2
    assert len(unique) == 2
    assert unique[0].id == "adzuna:2"  # richer copy (has pay) kept, first-seen position


def test_relevance_matches_core_title_words():
    variants = ["Data Analyst", "BI Analyst"]
    assert is_relevant("Senior Data Analyst II", variants)
    assert is_relevant("Data Analysts - Remote", variants)
    assert is_relevant("BI Analyst (Power BI)", variants)
    assert not is_relevant("Data Engineer", variants)
    assert not is_relevant("Business Development Executive", variants)
    assert not is_relevant("Analyst", ["Data Analyst"])


def test_filter_relevant_ignores_empty_variants():
    postings = [make_posting(1, "Data Analyst"), make_posting(2, "Chef")]
    assert [p.id for p in filter_relevant(postings, ["", "Data Analyst"])] == ["adzuna:1"]


def test_recency_buckets():
    now = datetime(2026, 12, 13, tzinfo=UTC)
    postings = [make_posting(i) for i in range(4)]
    postings = [
        p.model_copy(update={"created": now - timedelta(days=d)})
        for p, d in zip(postings, [1, 7, 20, 45], strict=True)
    ]
    postings.append(make_posting(9).model_copy(update={"created": None}))
    stats = recency_stats(postings, now)
    assert (stats.within_7_days, stats.within_30_days, stats.older, stats.unknown) == (2, 1, 1, 1)


def test_employer_counts_merge_spellings_and_skip_confidential():
    postings = [
        make_posting(1, company="Infosys Limited"),
        make_posting(2, company="Infosys"),
        make_posting(3, company="Confidential"),
        make_posting(4, company="TCS"),
    ]
    top, distinct, named = employer_counts(postings)
    assert top[0].postings == 2
    assert distinct == 2 and named == 3


def test_compute_market_metrics_counts():
    plan = SearchPlan(
        title_variants=["Data Analyst"],
        location="x",
        country_code="in",
        max_days_old=30,
        target_postings=100,
        rationale="r",
    )
    attempts = [
        SearchAttempt(attempt=0, plan=plan, fetched=12, unique_total=10, total_available=480)
    ]
    postings = [make_posting(i, salary=(1_000_000, 1_000_000) if i < 4 else None) for i in range(8)]
    metrics = compute_market_metrics(postings, attempts, "INR", FxRates(live=False))
    assert metrics.postings_fetched == 12
    assert metrics.duplicates_removed == 2
    assert metrics.filtered_irrelevant == 2
    assert metrics.relevant_postings == 8
    assert metrics.total_available == 480
    assert metrics.salary.disclosed == 4
    assert metrics.sources == {"adzuna": 8}


def test_exclusions_remove_other_jobs_that_share_a_word():
    variants = ["Registered Nurse", "Staff Nurse"]  # "Staff Nurse" alone would match any nurse
    exclude = ["veterinary", "dental", "data entry"]
    assert is_relevant("Registered Nurse (Nights)", variants, exclude)
    assert not is_relevant("Registered Veterinary Nurse", variants, exclude)
    assert not is_relevant("Dental Nurse", variants, exclude)
    assert is_relevant("Dental Nurse", variants)  # the problem the exclusions fix
    # Whole words only, plural-insensitive, and phrases must appear in order.
    assert excluded_term("Accidental Injury Nurse", exclude) is None
    assert excluded_term("Student Nurses", ["student nurse"]) == "student nurse"
    assert excluded_term("Data Entry Clerk", exclude) == "data entry"
    assert excluded_term("Entry Level Data Analyst", exclude) is None
