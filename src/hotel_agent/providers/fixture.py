"""A provider backed by a local JSON file, for tests, evals and offline demos.

The data never changes between runs, so a change in eval scores comes from a change in the
agent, not from prices or availability moving.
"""

from pathlib import Path

from pydantic import TypeAdapter

from hotel_agent.models import Hotel, SearchFilters, normalize_place_name
from hotel_agent.providers.base import UnsupportedCurrencyError

# src/hotel_agent/providers/fixture.py -> repo root is three folders up.
DEFAULT_PATH = Path(__file__).resolve().parents[3] / "data" / "hotels.json"

FIXTURE_CURRENCY = "CAD"


class FixtureProvider:
    """Serves hotels from a JSON file. Every hotel counts as available on every date."""

    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self._hotels = _load_hotels(path)

    def areas_by_city(self) -> dict[str, list[str]]:
        """Area names grouped by city, for the system prompt. Not part of HotelProvider.

        Grouping by city tells Claude that naming "Old Montreal" also names the city.
        """
        areas: dict[str, set[str]] = {}
        for hotel in self._hotels:
            if hotel.area is not None:
                areas.setdefault(hotel.city, set()).add(hotel.area)

        result = {}
        for city in sorted(areas):
            result[city] = sorted(areas[city])
        return result

    def search(self, filters: SearchFilters) -> list[Hotel]:
        if filters.currency != FIXTURE_CURRENCY:
            raise UnsupportedCurrencyError(
                f"The local dataset is priced in {FIXTURE_CURRENCY}, not {filters.currency}."
            )

        wanted_city = normalize_place_name(filters.city)
        results = []
        for hotel in self._hotels:
            if normalize_place_name(hotel.city) == wanted_city:
                results.append(hotel)
        return results


def _load_hotels(path: Path) -> list[Hotel]:
    """Read and validate the file. A bad record raises here, at load time, not mid-search."""
    hotels = TypeAdapter(list[Hotel]).validate_json(path.read_bytes())

    for hotel in hotels:
        if hotel.currency != FIXTURE_CURRENCY:
            raise ValueError(
                f"Hotel {hotel.id} is priced in {hotel.currency}; "
                f"the local dataset must be all {FIXTURE_CURRENCY}."
            )

    return hotels
