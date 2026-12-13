import pytest

from briefhound.analytics import annual_salary, salary_stats
from briefhound.jobs.fx import FxRates
from briefhound.jobs.salary import detect_period, infer_period, parse_salary_text
from tests.fakes import make_posting

FX = FxRates(live=False)


@pytest.mark.parametrize(
    ("text", "default", "expected"),
    [
        ("$110k - $125k", "USD", (110_000, 125_000, "USD", None)),
        ("$153.2k - $269.2k", "USD", (153_200, 269_200, "USD", None)),
        ("$25 - $30 an hour", "USD", (25, 30, "USD", "hour")),
        ("₹3,00,000 - ₹6,00,000 a year", "INR", (300_000, 600_000, "INR", "year")),
        ("5-8 LPA", "INR", (500_000, 800_000, "INR", "year")),
        ("£35,000 per annum", "GBP", (35_000, 35_000, "GBP", "year")),
        ("€4.500 - €5.000 per month", "EUR", (4_500, 5_000, "EUR", "month")),
        ("$95.5k", "USD", (95_500, 95_500, "USD", None)),
        ("Up to $100,000", "CAD", (100_000, 100_000, "CAD", None)),
        ("Rs. 45,000 per month", "USD", (45_000, 45_000, "INR", "month")),
    ],
)
def test_parse_salary_text(text, default, expected):
    parsed = parse_salary_text(text, default)
    assert (parsed.minimum, parsed.maximum, parsed.currency, parsed.period) == expected


@pytest.mark.parametrize("text", [None, "", "Competitive", "DOE"])
def test_unparseable_salaries_return_none(text):
    assert parse_salary_text(text, "USD") is None


def test_detect_period_variants():
    assert detect_period("£400 per day") == "day"
    assert detect_period("$2,000/week") == "week"
    assert detect_period("80k") is None


def test_infer_period_by_magnitude():
    assert infer_period(32) == "hour"
    assert infer_period(600) == "month"
    assert infer_period(11_900) == "year"  # INR 1,000,000 a year must stay annual
    assert infer_period(85_000) == "year"


def test_annual_salary_handles_hourly_monthly_and_currency():
    hourly = make_posting(1, salary=(20, 30), currency="USD")
    assert annual_salary(hourly, "USD", FX) == (25 * 2080, "hour")
    monthly = make_posting(2, salary=(100_000, 100_000), currency="INR", period="month")
    assert annual_salary(monthly, "INR", FX) == (1_200_000, "month")
    converted, _ = annual_salary(
        make_posting(3, salary=(840_000, 840_000), currency="INR", period="year"), "USD", FX
    )
    assert converted == pytest.approx(10_000)


def test_annual_salary_rejects_estimates_missing_and_implausible():
    assert annual_salary(make_posting(1), "INR", FX) is None
    assert (
        annual_salary(make_posting(2, salary=(900_000, 900_000), estimate=True), "INR", FX) is None
    )
    assert annual_salary(make_posting(3, salary=(5e9, 6e9), currency="USD"), "USD", FX) is None


def test_salary_stats_quartiles_are_exact():
    postings = [
        make_posting(i, salary=(v, v), currency="USD")
        for i, v in enumerate([50_000, 60_000, 70_000, 80_000, 90_000])
    ]
    stats = salary_stats([*postings, make_posting(9)], "USD", FX)
    assert (stats.p25, stats.median, stats.p75) == (60_000, 70_000, 80_000)
    assert (stats.minimum, stats.maximum) == (50_000, 90_000)
    assert stats.disclosed == 5 and stats.postings_considered == 6
    assert stats.disclosed_share == round(5 / 6, 3)


def test_salary_stats_single_and_empty():
    one = salary_stats([make_posting(1, salary=(70_000, 70_000), currency="USD")], "USD", FX)
    assert one.p25 == one.median == one.p75 == 70_000
    none = salary_stats([make_posting(1)], "USD", FX)
    assert none.median is None and none.disclosed == 0
