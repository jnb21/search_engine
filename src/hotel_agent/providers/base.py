"""The interface every hotel data source implements.

The agent only calls `search`, so swapping the local file for LiteAPI needs no change to the agent.
"""

from typing import Protocol

from hotel_agent.models import Hotel, SearchFilters


class UnsupportedCurrencyError(Exception):
    """The provider cannot return prices in the requested currency."""


class UnknownCityError(Exception):
    """The provider has no city by that name in that country."""


class ProviderError(Exception):
    """The provider could not be reached or refused the request (bad key, rate limit, outage)."""


class HotelProvider(Protocol):
    """Any class with a matching `search` method is a provider; no inheritance needed."""

    def search(self, filters: SearchFilters) -> list[Hotel]:
        """Return every hotel in the requested city, priced in the requested currency.

        Providers retrieve; they do not apply the budget or amenity filters. Those live in
        ranking.py so both providers share one implementation.
        """
        ...
