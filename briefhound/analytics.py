"""Deterministic market statistics. No LLM is involved in any number computed here."""

import math
import re
import statistics
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime

from briefhound.jobs.fx import FxRates
from briefhound.jobs.salary import PERIOD_MULTIPLIER, infer_period
from briefhound.schemas import (
    EmployerCount,
    MarketMetrics,
    Posting,
    PostingIndex,
    RecencyStats,
    SalaryStats,
    SearchAttempt,
)

# Annual pay outside this USD-equivalent range is treated as a data error (e.g. a misparsed number).
PLAUSIBLE_ANNUAL_USD = (1_500.0, 1_500_000.0)

_COMPANY_SUFFIXES = re.compile(
    r"\b(private|pvt|ltd|limited|inc|incorporated|llc|llp|plc|gmbh|corp|corporation|co|company"
    r"|technologies|technology|solutions|services|group|india|usa)\b"
)
_NON_WORD = re.compile(r"[^a-z0-9+# ]+")
_TITLE_NOISE = {
    "senior", "sr", "junior", "jr", "lead", "principal", "staff", "head", "associate", "entry",
    "level", "mid", "i", "ii", "iii", "iv", "of", "and", "the", "a", "an", "for", "with", "in",
    "to", "remote", "hybrid", "onsite", "intern", "trainee", "fresher", "experienced", "urgent",
    "hiring", "contract", "permanent", "full", "time", "part",
}  # fmt: skip
_HIDDEN_EMPLOYERS = {"confidential", "anonymous", "unknown", "not disclosed", "company"}


def _norm(text: str | None) -> str:
    return " ".join(_NON_WORD.sub(" ", (text or "").casefold()).split())


def _norm_company(text: str | None) -> str:
    return " ".join(_COMPANY_SUFFIXES.sub(" ", _norm(text)).split())


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


def title_tokens(title: str) -> set[str]:
    return {_stem(t) for t in _norm(title).split() if t not in _TITLE_NOISE}


def dedupe_key(posting: Posting) -> tuple[str, str, str]:
    location = _norm(posting.location).split(" ")[0] if posting.location else ""
    return (" ".join(sorted(title_tokens(posting.title))), _norm_company(posting.company), location)


def _richness(p: Posting) -> tuple[int, int, float]:
    has_pay = int(bool(p.salary_min or p.salary_max) and not p.salary_is_estimate)
    created = p.created.timestamp() if p.created else 0.0
    return has_pay, len(p.description), created


def dedupe(postings: Iterable[Posting]) -> tuple[list[Posting], int]:
    """Collapse the same job seen twice (same id, or same normalised title+company+city).

    Keeps the richest copy: disclosed pay first, then longer description, then most recent.
    Returns (unique postings in first-seen order, number removed).
    """
    chosen: dict[tuple[str, str, str], Posting] = {}
    order: list[tuple[str, str, str]] = []
    seen_ids: set[str] = set()
    total = 0
    for posting in postings:
        total += 1
        if posting.id in seen_ids:
            continue
        seen_ids.add(posting.id)
        key = dedupe_key(posting)
        if key not in chosen:
            chosen[key] = posting
            order.append(key)
        elif _richness(posting) > _richness(chosen[key]):
            chosen[key] = posting
    unique = [chosen[k] for k in order]
    return unique, total - len(unique)


def _words(text: str) -> list[str]:
    return [_stem(t) for t in _norm(text).split()]


def excluded_term(title: str, exclude: Iterable[str]) -> str | None:
    """The first exclusion that appears in title as whole words ('dental' excludes 'Dental
    Nurse' but not 'Accidental Damage Assessor'), or None."""
    words = _words(title)
    for term in exclude:
        wanted = _words(term)
        size = len(wanted)
        if size and any(words[i : i + size] == wanted for i in range(len(words) - size + 1)):
            return term
    return None


def is_relevant(title: str, variants: Iterable[str], exclude: Iterable[str] = ()) -> bool:
    """A posting is relevant if its title contains at least two thirds of the meaningful words
    of any searched title variant ('Senior Data Analyst II' matches 'Data Analyst') and none of
    the plan's exclusions ('Dental Nurse' is not a 'Registered Nurse')."""
    if excluded_term(title, exclude):
        return False
    posting_tokens = title_tokens(title)
    for variant in variants:
        wanted = title_tokens(variant)
        if wanted and len(wanted & posting_tokens) >= max(1, math.ceil(len(wanted) * 2 / 3)):
            return True
    return False


def filter_relevant(
    postings: Iterable[Posting], variants: Iterable[str], exclude: Iterable[str] = ()
) -> list[Posting]:
    variants = [v for v in variants if v]
    exclude = list(exclude)
    return [p for p in postings if is_relevant(p.title, variants, exclude)]


# --- Salary ---------------------------------------------------------------------------------


def annual_salary(posting: Posting, target_currency: str, fx: FxRates) -> tuple[float, str] | None:
    """Return (annual midpoint in target currency, period used) or None if unusable."""
    values = [v for v in (posting.salary_min, posting.salary_max) if v and v > 0]
    if not values or posting.salary_is_estimate:
        return None
    currency = (posting.salary_currency or target_currency).upper()
    midpoint = sum(values) / len(values)
    usd = fx.to_usd(midpoint, currency)
    if usd is None:
        return None
    period = posting.salary_period or infer_period(usd)
    annual = midpoint * PERIOD_MULTIPLIER[period]
    annual_usd = usd * PERIOD_MULTIPLIER[period]
    if not PLAUSIBLE_ANNUAL_USD[0] <= annual_usd <= PLAUSIBLE_ANNUAL_USD[1]:
        return None
    converted = fx.convert(annual, currency, target_currency)
    return (converted, period) if converted is not None else None


def salary_stats(postings: list[Posting], target_currency: str, fx: FxRates) -> SalaryStats:
    annual: list[float] = []
    periods: Counter[str] = Counter()
    converted_from: Counter[str] = Counter()
    estimates = 0
    for posting in postings:
        if posting.salary_is_estimate and (posting.salary_min or posting.salary_max):
            estimates += 1
            continue
        result = annual_salary(posting, target_currency, fx)
        if result is None:
            continue
        value, period = result
        annual.append(value)
        if period != "year":
            periods[period] += 1
        source_ccy = (posting.salary_currency or target_currency).upper()
        if source_ccy != target_currency.upper():
            converted_from[source_ccy] += 1

    stats = SalaryStats(
        currency=target_currency.upper(),
        postings_considered=len(postings),
        disclosed=len(annual),
        disclosed_share=round(len(annual) / len(postings), 3) if postings else 0.0,
        estimates_excluded=estimates,
        converted_periods=dict(periods),
        currency_converted_from=dict(converted_from),
    )
    if annual:
        annual.sort()
        if len(annual) >= 2:
            p25, median, p75 = statistics.quantiles(annual, n=4, method="inclusive")
        else:
            p25 = median = p75 = annual[0]
        stats.p25, stats.median, stats.p75 = round(p25), round(median), round(p75)
        stats.minimum, stats.maximum = round(annual[0]), round(annual[-1])
    return stats


# --- Demand ---------------------------------------------------------------------------------


def recency_stats(postings: list[Posting], now: datetime | None = None) -> RecencyStats:
    now = now or datetime.now(UTC)
    stats = RecencyStats()
    dates = []
    for posting in postings:
        if not posting.created:
            stats.unknown += 1
            continue
        dates.append(posting.created)
        age = (now - posting.created).days
        if age <= 7:
            stats.within_7_days += 1
        elif age <= 30:
            stats.within_30_days += 1
        else:
            stats.older += 1
    if dates:
        stats.newest, stats.oldest = max(dates), min(dates)
    return stats


def employer_counts(postings: list[Posting]) -> tuple[list[EmployerCount], int, int]:
    """Return (top employers, distinct employers, postings with a named employer)."""
    counts: Counter[str] = Counter()
    display: dict[str, Counter[str]] = {}
    for posting in postings:
        key = _norm_company(posting.company)
        if not key or key in _HIDDEN_EMPLOYERS:
            continue
        counts[key] += 1
        display.setdefault(key, Counter())[posting.company.strip()] += 1
    top = [
        EmployerCount(name=display[key].most_common(1)[0][0], postings=n)
        for key, n in counts.most_common(10)
    ]
    return top, len(counts), sum(counts.values())


def compute_market_metrics(
    postings: list[Posting],
    attempts: list[SearchAttempt],
    target_currency: str,
    fx: FxRates,
    now: datetime | None = None,
) -> MarketMetrics:
    fetched = sum(a.fetched for a in attempts)
    unique_total = attempts[-1].unique_total if attempts else len(postings)
    top, distinct, named = employer_counts(postings)
    top5 = sum(e.postings for e in top[:5])
    return MarketMetrics(
        postings_fetched=fetched,
        duplicates_removed=max(0, fetched - unique_total),
        relevant_postings=len(postings),
        filtered_irrelevant=max(0, unique_total - len(postings)),
        total_available=max((a.total_available or 0 for a in attempts), default=0) or None,
        sources=dict(Counter(p.source for p in postings)),
        recency=recency_stats(postings, now),
        top_employers=top,
        distinct_employers=distinct,
        postings_with_employer=named,
        top5_employer_share=round(top5 / named, 3) if named else 0.0,
        salary=salary_stats(postings, target_currency, fx),
    )


def index_postings(
    postings: list[Posting],
    metrics: MarketMetrics,
    target_currency: str,
    fx: FxRates,
    now: datetime | None = None,
) -> PostingIndex:
    """Record which postings each statistic counted, using the same rules as the statistics.

    Pass the same `now` used for compute_market_metrics so the recency subsets match its counts.
    """
    now = now or datetime.now(UTC)
    top5 = {_norm_company(e.name) for e in metrics.top_employers[:5]}
    groups: dict[str, list[str]] = {
        "all": [],
        "last_7_days": [],
        "last_30_days": [],
        "with_employer": [],
        "top5_employers": [],
        "pay_disclosed": [],
    }
    annual: dict[str, float] = {}
    for posting in postings:
        groups["all"].append(posting.id)
        if posting.created:
            age = (now - posting.created).days
            if age <= 7:
                groups["last_7_days"].append(posting.id)
            if age <= 30:
                groups["last_30_days"].append(posting.id)
        company = _norm_company(posting.company)
        if company and company not in _HIDDEN_EMPLOYERS:
            groups["with_employer"].append(posting.id)
            if company in top5:
                groups["top5_employers"].append(posting.id)
        result = annual_salary(posting, target_currency, fx)
        if result is not None:
            groups["pay_disclosed"].append(posting.id)
            annual[posting.id] = round(result[0])
    return PostingIndex(groups=groups, annual_pay=annual)
