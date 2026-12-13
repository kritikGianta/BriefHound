from briefhound.skills import canonical_skill, count_skills, keyword_skills, normalise_skills
from tests.fakes import make_posting


def test_spelling_variants_merge_to_canonical_names():
    assert canonical_skill("Postgres") == "PostgreSQL"
    assert canonical_skill("postgresql") == "PostgreSQL"
    assert canonical_skill("JS") == "JavaScript"
    assert canonical_skill("React.js") == "React"
    assert canonical_skill("MS Excel") == "Excel"
    assert canonical_skill("Strong SQL skills") == "SQL"
    assert canonical_skill("experience with Postgres") == "PostgreSQL"


def test_generic_and_noisy_skills_dropped():
    assert canonical_skill("teamwork") is None
    assert canonical_skill("experience") is None
    assert canonical_skill("a very long description that is clearly not a skill name") is None


def test_unknown_skills_kept_with_tidy_case():
    assert canonical_skill("SAS") == "SAS"
    assert canonical_skill("process mining") == "Process Mining"


def test_normalise_dedupes_within_a_posting():
    assert normalise_skills(["Postgres", "PostgreSQL", "SQL", "sql"]) == ["PostgreSQL", "SQL"]


def test_count_skills_once_per_posting_and_ranks():
    counts, with_skills = count_skills(
        {"a": ["SQL", "Python", "SQL"], "b": ["SQL"], "c": ["Excel", "Python"], "d": []}
    )
    assert with_skills == 3  # "d" names no skills, so it is not in the denominator
    assert [(c.skill, c.postings, c.share) for c in counts] == [
        ("Python", 2, 0.667),
        ("SQL", 2, 0.667),
        ("Excel", 1, 0.333),
    ]


def test_keyword_fallback_finds_known_skills_without_false_short_matches():
    posting = make_posting(
        1, "Data Analyst", description="Build Power BI dashboards on Postgres; go-getter attitude."
    )
    skills = keyword_skills(posting)
    assert "Power BI" in skills and "PostgreSQL" in skills
    assert "Go" not in skills
