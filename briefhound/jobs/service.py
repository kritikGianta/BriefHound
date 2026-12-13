"""Provider fallback chain with caching and a per-run API call budget."""

import logging
import math
import threading
from dataclasses import dataclass, field

from briefhound.jobs.cache import ResponseCache
from briefhound.jobs.http import ProviderError
from briefhound.jobs.providers import JobProvider, SearchQuery
from briefhound.schemas import Posting

log = logging.getLogger(__name__)


class CallBudget:
    """Caps live API calls for one agent run; cache hits do not count."""

    def __init__(self, limit: int):
        self.limit = max(0, limit)
        self.used = 0
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            if self.used >= self.limit:
                return False
            self.used += 1
            return True

    @property
    def remaining(self) -> int:
        return self.limit - self.used


@dataclass
class SearchOutcome:
    query: SearchQuery
    postings: list[Posting] = field(default_factory=list)
    provider: str | None = None
    providers_tried: list[str] = field(default_factory=list)
    api_calls: int = 0
    cache_hits: int = 0
    total_available: int | None = None
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        where = self.query.location or "whole country"
        head = f"'{self.query.title}' in {where} ({self.query.country}, <= {self.query.max_days_old} days)"
        if self.postings:
            total = f" of ~{self.total_available} available" if self.total_available else ""
            text = f"Found {len(self.postings)} postings{total} for {head} via {self.provider}."
        else:
            text = f"No postings found for {head}."
        if self.errors:
            text += " Issues: " + "; ".join(self.errors[:3])
        return text


class JobSearchService:
    def __init__(
        self,
        providers: list[JobProvider],
        cache: ResponseCache | None = None,
        max_pages_per_query: int = 4,
    ):
        self.providers = providers
        self.cache = cache
        self.max_pages = max_pages_per_query

    @property
    def provider_names(self) -> list[str]:
        return [p.name for p in self.providers if p.available()]

    def search(
        self, query: SearchQuery, max_results: int = 50, budget: CallBudget | None = None
    ) -> SearchOutcome:
        outcome = SearchOutcome(query=query)
        for provider in self.providers:
            if not provider.available():
                continue
            if not provider.supports(query.country):
                outcome.errors.append(f"{provider.name} does not cover '{query.country}'")
                continue
            outcome.providers_tried.append(provider.name)
            postings, total, failed = self._collect(provider, query, max_results, budget, outcome)
            if postings:
                outcome.postings = postings[:max_results]
                outcome.provider = provider.name
                outcome.total_available = total
                return outcome
            if not failed:
                log.info(
                    "%s returned no postings for %s; trying next provider", provider.name, query
                )
        return outcome

    def _collect(
        self,
        provider: JobProvider,
        query: SearchQuery,
        max_results: int,
        budget: CallBudget | None,
        outcome: SearchOutcome,
    ) -> tuple[list[Posting], int | None, bool]:
        pages = min(self.max_pages, max(1, math.ceil(max_results / provider.page_size)))
        collected: list[Posting] = []
        total: int | None = None
        for page in range(1, pages + 1):
            params = provider.cache_params(query, page)
            raw = self.cache.get(provider.name, params) if self.cache else None
            if raw is not None:
                outcome.cache_hits += 1
            else:
                if budget is not None and not budget.take():
                    outcome.errors.append("API call budget for this run is used up")
                    return collected, total, True
                try:
                    raw = provider.fetch_page(query, page)
                except ProviderError as exc:
                    outcome.api_calls += 1
                    outcome.errors.append(str(exc))
                    log.warning("Provider failure: %s", exc)
                    return collected, total, True
                outcome.api_calls += 1
                if self.cache:
                    self.cache.set(provider.name, params, raw)
            try:
                postings, page_total = provider.parse(raw, query)
            except ProviderError as exc:
                outcome.errors.append(str(exc))
                return collected, total, True
            total = page_total if page_total is not None else total
            collected.extend(postings)
            if len(postings) < provider.page_size or len(collected) >= max_results:
                break
        return collected, total, False
