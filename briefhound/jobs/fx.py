"""Exchange rates for putting pay in one currency.

Live rates come from the free, keyless Frankfurter API (ECB data) and are cached for a day.
If that fails, a static table of approximate rates is used and the brief says so.
"""

import logging

import requests

from briefhound.jobs.cache import ResponseCache

log = logging.getLogger(__name__)

# Units of currency per 1 USD, approximate; only used if live rates are unavailable.
STATIC_PER_USD = {
    "USD": 1.0, "EUR": 0.92, "GBP": 0.79, "INR": 84.0, "CAD": 1.37, "AUD": 1.52, "NZD": 1.66,
    "SGD": 1.35, "CHF": 0.88, "ZAR": 18.2, "BRL": 5.4, "MXN": 17.5, "PLN": 4.0, "JPY": 150.0,
    "AED": 3.67,
}  # fmt: skip

_URL = "https://api.frankfurter.dev/v1/latest"


class FxRates:
    def __init__(self, cache: ResponseCache | None = None, timeout: float = 5.0, live: bool = True):
        self._cache = cache
        self._timeout = timeout
        self._live = live
        self._per_usd: dict[str, float] | None = None
        self.source = "static table"

    def _load(self) -> dict[str, float]:
        if self._per_usd is not None:
            return self._per_usd
        rates = dict(STATIC_PER_USD)
        if self._live:
            try:
                params = {"base": "USD"}
                data = self._cache.get("fx", params) if self._cache else None
                if data is None:
                    response = requests.get(_URL, params=params, timeout=self._timeout)
                    response.raise_for_status()
                    data = response.json()
                    if self._cache:
                        self._cache.set("fx", params, data)
                rates.update({k.upper(): float(v) for k, v in data.get("rates", {}).items()})
                self.source = f"Frankfurter (ECB) rates of {data.get('date', 'today')}"
            except (requests.RequestException, ValueError, TypeError) as exc:
                log.warning(
                    "Live FX rates unavailable (%s); using static table", type(exc).__name__
                )
        self._per_usd = rates
        return rates

    def known(self, currency: str) -> bool:
        return currency.upper() in self._load()

    def convert(self, amount: float, from_ccy: str, to_ccy: str) -> float | None:
        from_ccy, to_ccy = from_ccy.upper(), to_ccy.upper()
        if from_ccy == to_ccy:
            return amount
        rates = self._load()
        if from_ccy not in rates or to_ccy not in rates:
            return None
        return amount / rates[from_ccy] * rates[to_ccy]

    def to_usd(self, amount: float, currency: str) -> float | None:
        return self.convert(amount, currency, "USD")
