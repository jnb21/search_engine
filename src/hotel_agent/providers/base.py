"""The interface every hotel data source implements.

The agent only calls `search`, so swapping the local file for LiteAPI needs no change to the agent.
"""

from typing import Protocol, runtime_checkable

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


@runtime_checkable
class AreaLocator(Protocol):
    """Optional extra for providers that can find a neighbourhood's exact center.

    The local file does not need it (its hotels carry area names). runtime_checkable lets
    run_search ask "can this provider locate areas?" with isinstance.
    """

    def locate_area(self, filters: SearchFilters) -> tuple[float, float] | None:
        """(latitude, longitude) of filters.area in filters.city, or None if not found."""
        ...
