"""Job data providers. Each one turns a SearchQuery page into normalised Posting objects.

fetch_page returns the raw JSON so the service can cache it verbatim; parse turns it into
postings. cache_params never contains credentials.
"""

import html
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

import requests

from briefhound.jobs.countries import ADZUNA_COUNTRIES, country_name, currency_for
from briefhound.jobs.http import ProviderError, request_json
from briefhound.jobs.salary import parse_salary_text
from briefhound.schemas import Posting

log = logging.getLogger(__name__)

_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class SearchQuery:
    title: str
    location: str
    country: str
    max_days_old: int = 30


class JobProvider(Protocol):
    name: str
    page_size: int

    def available(self) -> bool: ...
    def supports(self, country: str) -> bool: ...
    def cache_params(self, query: SearchQuery, page: int) -> dict[str, Any]: ...
    def fetch_page(self, query: SearchQuery, page: int) -> Any: ...
    def parse(self, raw: Any, query: SearchQuery) -> tuple[list[Posting], int | None]: ...


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(_TAG.sub(" ", value)).replace("\xa0", " ")
    return " ".join(text.replace("*", " ").split())


def parse_datetime(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    # Jooble sends 7 fractional digits; trim to the 6 that datetime supports.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class AdzunaProvider:
    name = "adzuna"
    page_size = 50
    base_url = "https://api.adzuna.com/v1/api/jobs"

    def __init__(
        self,
        app_id: str | None,
        app_key: str | None,
        session: requests.Session | None = None,
        timeout: float = 10.0,
        sleep: Callable[[float], None] | None = None,
    ):
        self._app_id = app_id
        self._app_key = app_key
        self._session = session or requests.Session()
        self._timeout = timeout
        self._sleep_kwargs = {"sleep": sleep} if sleep else {}

    def available(self) -> bool:
        return bool(self._app_id and self._app_key)

    def supports(self, country: str) -> bool:
        return country in ADZUNA_COUNTRIES

    def cache_params(self, query: SearchQuery, page: int) -> dict[str, Any]:
        return {
            "what": query.title,
            "where": query.location,
            "country": query.country,
            "max_days_old": query.max_days_old,
            "page": page,
            "results_per_page": self.page_size,
        }

    def fetch_page(self, query: SearchQuery, page: int) -> Any:
        if not self.supports(query.country):
            raise ProviderError(self.name, "unsupported", f"country '{query.country}'")
        params: dict[str, Any] = {
            "app_id": self._app_id,
            "app_key": self._app_key,
            "results_per_page": self.page_size,
            "what": query.title,
            "max_days_old": query.max_days_old,
            "content-type": "application/json",
        }
        if query.location:
            params["where"] = query.location
        return request_json(
            self._session,
            "GET",
            f"{self.base_url}/{query.country}/search/{page}",
            provider=self.name,
            timeout=self._timeout,
            params=params,
            **self._sleep_kwargs,
        )

    def parse(self, raw: Any, query: SearchQuery) -> tuple[list[Posting], int | None]:
        if not isinstance(raw, dict):
            raise ProviderError(self.name, "bad_response", "unexpected payload shape")
        currency = currency_for(query.country)
        postings = []
        for item in raw.get("results") or []:
            try:
                postings.append(
                    Posting(
                        id=f"adzuna:{item['id']}",
                        source="adzuna",
                        title=clean_text(item.get("title")) or "Untitled",
                        company=clean_text((item.get("company") or {}).get("display_name")) or None,
                        location=clean_text((item.get("location") or {}).get("display_name"))
                        or None,
                        description=clean_text(item.get("description")),
                        url=item.get("redirect_url"),
                        created=parse_datetime(item.get("created")),
                        salary_min=_float(item.get("salary_min")),
                        salary_max=_float(item.get("salary_max")),
                        salary_currency=currency,
                        salary_period=None,
                        salary_is_estimate=str(item.get("salary_is_predicted", "0")) == "1",
                        contract_type=item.get("contract_time") or item.get("contract_type"),
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                log.debug("Skipping malformed Adzuna item: %s", exc)
        total = raw.get("count")
        return postings, int(total) if isinstance(total, int | float) else None


class JoobleProvider:
    name = "jooble"
    page_size = 50
    base_url = "https://jooble.org/api"

    def __init__(
        self,
        api_key: str | None,
        session: requests.Session | None = None,
        timeout: float = 10.0,
        sleep: Callable[[float], None] | None = None,
    ):
        self._api_key = api_key
        self._session = session or requests.Session()
        self._timeout = timeout
        self._sleep_kwargs = {"sleep": sleep} if sleep else {}

    def available(self) -> bool:
        return bool(self._api_key)

    def supports(self, country: str) -> bool:
        return True

    @staticmethod
    def _location(query: SearchQuery) -> str:
        # Jooble has no country parameter, so the country must be part of the location text.
        name = country_name(query.country)
        if not query.location:
            return name
        if query.country == "us" or name.casefold() in query.location.casefold():
            return query.location
        return f"{query.location}, {name}"

    def cache_params(self, query: SearchQuery, page: int) -> dict[str, Any]:
        return {
            "keywords": query.title,
            "location": self._location(query),
            "max_days_old": query.max_days_old,
            "page": page,
        }

    def fetch_page(self, query: SearchQuery, page: int) -> Any:
        since = date.today() - timedelta(days=query.max_days_old)
        body = {
            "keywords": query.title,
            "location": self._location(query),
            "page": str(page),
            "ResultOnPage": str(self.page_size),
            "datecreatedfrom": since.isoformat(),
        }
        return request_json(
            self._session,
            "POST",
            f"{self.base_url}/{self._api_key}",
            provider=self.name,
            timeout=self._timeout,
            json_body=body,
            **self._sleep_kwargs,
        )

    def parse(self, raw: Any, query: SearchQuery) -> tuple[list[Posting], int | None]:
        if not isinstance(raw, dict):
            raise ProviderError(self.name, "bad_response", "unexpected payload shape")
        currency = currency_for(query.country)
        cutoff = datetime.now(UTC) - timedelta(days=query.max_days_old)
        postings = []
        for item in raw.get("jobs") or []:
            try:
                created = parse_datetime(item.get("updated"))
                if created and created < cutoff:
                    continue
                salary_text = clean_text(item.get("salary")) or None
                parsed = parse_salary_text(salary_text, currency)
                postings.append(
                    Posting(
                        id=f"jooble:{item['id']}",
                        source="jooble",
                        title=clean_text(item.get("title")) or "Untitled",
                        company=clean_text(item.get("company")) or None,
                        location=clean_text(item.get("location")) or None,
                        description=clean_text(item.get("snippet")),
                        url=item.get("link"),
                        created=created,
                        salary_min=parsed.minimum if parsed else None,
                        salary_max=parsed.maximum if parsed else None,
                        salary_currency=parsed.currency if parsed else None,
                        salary_period=parsed.period if parsed else None,
                        salary_text=salary_text,
                        contract_type=clean_text(item.get("type")) or None,
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                log.debug("Skipping malformed Jooble item: %s", exc)
        total = raw.get("totalCount")
        return postings, int(total) if isinstance(total, int | float) else None
