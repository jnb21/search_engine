"""Wording shared by every front end (CLI and web), so they never drift apart."""

from datetime import date

import anthropic

from hotel_agent.agent import UnderstandingFailed
from hotel_agent.models import SearchFilters
from hotel_agent.providers.base import ProviderError, UnknownCityError, UnsupportedCurrencyError

NO_RESULTS_MESSAGE = (
    "No hotels match these filters. Try a higher budget or fewer required amenities."
)

# Errors a user can act on. Anything else is a bug and should surface as one.
EXPECTED_ERRORS = (
    UnderstandingFailed,
    UnsupportedCurrencyError,
    UnknownCityError,
    ProviderError,
    anthropic.APIError,
)


def describe_filters(filters: SearchFilters) -> str:
    """'Montreal (Old Montreal) · Dec 11–13 · ≤ 200 CAD/night · gym · prefers quiet'."""
    place = filters.city
    if filters.area:
        place += f" ({filters.area})"

    parts = [place, date_range(filters.check_in, filters.check_out)]
    if filters.max_price_per_night is not None:
        parts.append(f"≤ {filters.max_price_per_night} {filters.currency}/night")
    if filters.required_amenities:
        parts.append(", ".join(filters.required_amenities))
    if filters.preferences:
        parts.append("prefers " + ", ".join(filters.preferences))
    return " · ".join(parts)


def date_range(check_in: date, check_out: date) -> str:
    """'Dec 11–13' within a month, 'Dec 30–Jan 2' across months."""
    start = f"{check_in.strftime('%b')} {check_in.day}"
    if (check_in.year, check_in.month) == (check_out.year, check_out.month):
        return f"{start}–{check_out.day}"
    return f"{start}–{check_out.strftime('%b')} {check_out.day}"


def friendly_error(error: BaseException) -> str:
    """One plain sentence for an expected error. Order matters: most specific first."""
    if isinstance(error, UnderstandingFailed):
        return f"Sorry, I could not turn that into a search: {error}"
    if isinstance(error, (UnsupportedCurrencyError, UnknownCityError, ProviderError)):
        return str(error)
    # These are all subclasses of anthropic.APIError.
    if isinstance(error, anthropic.AuthenticationError):
        return "The Anthropic API key was rejected. Check ANTHROPIC_API_KEY in .env."
    if isinstance(error, anthropic.RateLimitError):
        return "Rate limited by the Anthropic API. Wait a moment and try again."
    if isinstance(error, anthropic.APIConnectionError):
        return "Could not reach the Anthropic API. Check your internet connection."
    if isinstance(error, anthropic.APIStatusError):
        return f"The Anthropic API returned an error ({error.status_code}). Try again."
    return "Something went wrong with the search. Try again."
