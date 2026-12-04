"""Command-line entry point: `hotel-search 'a quiet hotel in Old Montreal under $200...'`.

Kept thin on purpose: parse arguments, wire up the real client and provider, run the search,
print the result. All the logic lives in agent.py and is tested there.
"""

import argparse
import os
import sys
from collections.abc import Callable
from datetime import date

import anthropic
from anthropic.types import Message

from hotel_agent.agent import SearchResult, UnderstandingFailed, run_search
from hotel_agent.providers.base import (
    HotelProvider,
    ProviderError,
    UnknownCityError,
    UnsupportedCurrencyError,
)
from hotel_agent.providers.fixture import FixtureProvider
from hotel_agent.providers.liteapi import LiteAPIProvider

NO_KEY_MESSAGE = (
    "No Anthropic API key found. Put ANTHROPIC_API_KEY in .env and run:\n"
    '  uv run --env-file .env hotel-search "your request"'
)
NO_LITEAPI_KEY_MESSAGE = (
    "No LiteAPI key found. Put LITEAPI_KEY in .env, or search the local Montreal test data:\n"
    '  uv run --env-file .env hotel-search --provider fixture "your request"'
)
NO_RESULTS_MESSAGE = (
    "No hotels match these filters. Try a higher budget or fewer required amenities."
)


def ask_user(question: str) -> str:
    print(f"\n{question}")
    return input("> ")


def format_results(result: SearchResult) -> str:
    lines = [f"Searching: {_describe_filters(result)}"]
    if result.filters.unsupported_requests:
        unsupported = ", ".join(result.filters.unsupported_requests)
        lines.append(f"Note: I can't filter on: {unsupported}. Check it with the hotel.")
    lines.append("")

    if not result.items:
        lines.append(NO_RESULTS_MESSAGE)
        return "\n".join(lines)

    for position, item in enumerate(result.items, start=1):
        hotel = item.ranked.hotel
        amenities = ", ".join(hotel.amenities)
        rating = f"★ {hotel.rating}" if hotel.rating is not None else "unrated"
        distance = ""
        if item.ranked.distance_km is not None and result.filters.area:
            distance = f" · {item.ranked.distance_km:.1f} km from {result.filters.area}"
        lines.append(
            f"{position}. {hotel.name} — {hotel.price_per_night} {hotel.currency}/night"
            f" · {rating}{distance} · {amenities}"
        )
        lines.append(f"   {item.reason}")
    return "\n".join(lines)


def _describe_filters(result: SearchResult) -> str:
    filters = result.filters
    place = filters.city
    if filters.area:
        place += f" ({filters.area})"

    parts = [place, _date_range(filters.check_in, filters.check_out)]
    if filters.max_price_per_night is not None:
        parts.append(f"≤ {filters.max_price_per_night} {filters.currency}/night")
    if filters.required_amenities:
        parts.append(", ".join(filters.required_amenities))
    if filters.preferences:
        parts.append("prefers " + ", ".join(filters.preferences))
    return " · ".join(parts)


def _date_range(check_in: date, check_out: date) -> str:
    """'Dec 11–13' within a month, 'Dec 30–Jan 2' across months."""
    start = f"{check_in.strftime('%b')} {check_in.day}"
    if (check_in.year, check_in.month) == (check_out.year, check_out.month):
        return f"{start}–{check_out.day}"
    return f"{start}–{check_out.strftime('%b')} {check_out.day}"


def main(
    argv: list[str] | None = None,
    create_message: Callable[..., Message] | None = None,
    provider: HotelProvider | None = None,
) -> int:
    """Run one search. Returns the exit code.

    Tests pass `create_message` and `provider` to avoid the network.
    """
    parser = argparse.ArgumentParser(
        prog="hotel-search", description="Describe the stay you want; get hotels that fit."
    )
    parser.add_argument("request", nargs="?", help="What you are looking for, in plain language.")
    parser.add_argument(
        "--today",
        type=date.fromisoformat,
        default=None,
        help="Pretend today is this date (YYYY-MM-DD), for reproducible demos.",
    )
    parser.add_argument(
        "--provider",
        choices=["liteapi", "fixture"],
        default="liteapi",
        help="liteapi: real hotels (default). fixture: the local Montreal test data.",
    )
    args = parser.parse_args(argv)

    if create_message is None:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            print(NO_KEY_MESSAGE, file=sys.stderr)
            return 1
        create_message = anthropic.Anthropic().messages.create

    known_areas = None
    if provider is None:
        if args.provider == "fixture":
            fixture = FixtureProvider()
            provider, known_areas = fixture, fixture.areas_by_city()
        else:
            liteapi_key = os.environ.get("LITEAPI_KEY")
            if not liteapi_key:
                print(NO_LITEAPI_KEY_MESSAGE, file=sys.stderr)
                return 1
            provider = LiteAPIProvider(liteapi_key)

    request = args.request or input("What kind of stay are you looking for?\n> ")
    today = args.today or date.today()

    try:
        result = run_search(
            request, today, create_message, ask_user, provider, known_areas=known_areas
        )
    except UnderstandingFailed as error:
        return _fail(f"Sorry, I could not turn that into a search: {error}")
    except (UnsupportedCurrencyError, UnknownCityError, ProviderError) as error:
        return _fail(str(error))
    # Most specific first: these are all subclasses of anthropic.APIError.
    except anthropic.AuthenticationError:
        return _fail("The Anthropic API key was rejected. Check ANTHROPIC_API_KEY in .env.")
    except anthropic.RateLimitError:
        return _fail("Rate limited by the Anthropic API. Wait a moment and try again.")
    except anthropic.APIConnectionError:
        return _fail("Could not reach the Anthropic API. Check your internet connection.")
    except anthropic.APIStatusError as error:
        return _fail(f"The Anthropic API returned an error ({error.status_code}). Try again.")

    print()
    print(format_results(result))
    return 0


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
