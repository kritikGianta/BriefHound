"""Country codes, names and currencies used to route searches and normalise pay."""

ADZUNA_COUNTRIES = {
    "at", "au", "be", "br", "ca", "ch", "de", "es", "fr", "gb",
    "in", "it", "mx", "nl", "nz", "pl", "sg", "us", "za",
}  # fmt: skip

COUNTRY_NAMES = {
    "at": "Austria", "au": "Australia", "be": "Belgium", "br": "Brazil", "ca": "Canada",
    "ch": "Switzerland", "de": "Germany", "es": "Spain", "fr": "France", "gb": "United Kingdom",
    "ie": "Ireland", "in": "India", "it": "Italy", "jp": "Japan", "mx": "Mexico",
    "nl": "Netherlands", "nz": "New Zealand", "pl": "Poland", "sg": "Singapore",
    "us": "United States", "za": "South Africa", "ae": "United Arab Emirates",
}  # fmt: skip

COUNTRY_CURRENCY = {
    "at": "EUR", "au": "AUD", "be": "EUR", "br": "BRL", "ca": "CAD", "ch": "CHF", "de": "EUR",
    "es": "EUR", "fr": "EUR", "gb": "GBP", "ie": "EUR", "in": "INR", "it": "EUR", "jp": "JPY",
    "mx": "MXN", "nl": "EUR", "nz": "NZD", "pl": "PLN", "sg": "SGD", "us": "USD", "za": "ZAR",
    "ae": "AED",
}  # fmt: skip

_ALIASES = {
    "uk": "gb", "england": "gb", "scotland": "gb", "wales": "gb", "great britain": "gb",
    "britain": "gb", "united kingdom": "gb", "usa": "us", "u.s.": "us", "u.s.a.": "us",
    "united states of america": "us", "america": "us", "bharat": "in", "uae": "ae",
    "deutschland": "de", "holland": "nl", "the netherlands": "nl",
}  # fmt: skip

_BY_NAME = {name.casefold(): code for code, name in COUNTRY_NAMES.items()}


def to_country_code(value: str | None) -> str | None:
    """Accept an ISO code or a country name ('India', 'UK', 'us') and return a lowercase code."""
    if not value:
        return None
    text = value.strip().casefold().rstrip(".")
    if len(text) == 2 and text.isalpha():
        return "gb" if text == "uk" else text
    return _ALIASES.get(text) or _BY_NAME.get(text)


def currency_for(country_code: str | None) -> str:
    return COUNTRY_CURRENCY.get((country_code or "").lower(), "USD")


def country_name(country_code: str | None) -> str:
    code = (country_code or "").lower()
    return COUNTRY_NAMES.get(code, code.upper())
