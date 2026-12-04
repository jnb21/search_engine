import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from hotel_agent.models import SearchFilters
from hotel_agent.providers.base import UnsupportedCurrencyError
from hotel_agent.providers.fixture import FixtureProvider


def make_filters(**overrides):
    data = {
        "city": "Montreal",
        "country_code": "CA",
        "check_in": "2026-12-11",
        "check_out": "2026-12-13",
        "currency": "CAD",
    }
    data.update(overrides)
    return SearchFilters.model_validate(data)


@pytest.fixture(scope="module")
def montreal_hotels():
    return FixtureProvider().search(make_filters())


def test_dataset_has_30_hotels(montreal_hotels):
    assert len(montreal_hotels) == 30


def test_hotel_ids_are_unique(montreal_hotels):
    ids = [hotel.id for hotel in montreal_hotels]

    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("city", ["montreal", "MONTREAL", "  Montreal  ", "Montréal", "MONTRÉAL"])
def test_city_match_ignores_case_spaces_and_accents(city):
    assert len(FixtureProvider().search(make_filters(city=city))) == 30


def test_search_keeps_only_the_requested_city(tmp_path):
    """The real dataset is all Montreal, so only a mixed file proves other cities are excluded."""
    records = []
    for hotel_id, city in [("m1", "Montreal"), ("t1", "Toronto"), ("m2", "Montréal")]:
        records.append(
            {
                "id": hotel_id,
                "name": f"Hotel {hotel_id}",
                "city": city,
                "area": "Downtown",
                "price_per_night": "100.00",
                "currency": "CAD",
                "rating": 4.0,
                "amenities": [],
                "description": "A test hotel.",
            }
        )
    mixed_file = tmp_path / "hotels.json"
    mixed_file.write_text(json.dumps(records))

    results = FixtureProvider(path=mixed_file).search(make_filters(city="Montréal"))

    found_ids = []
    for hotel in results:
        found_ids.append(hotel.id)
    assert found_ids == ["m1", "m2"]


def test_areas_are_grouped_by_city_distinct_and_sorted():
    areas = FixtureProvider().areas_by_city()

    assert list(areas) == ["Montreal"]
    assert areas["Montreal"] == sorted(set(areas["Montreal"]))
    assert "Old Montreal" in areas["Montreal"]
    assert len(areas["Montreal"]) == 7


def test_unknown_city_returns_nothing():
    assert FixtureProvider().search(make_filters(city="Toronto")) == []


def test_other_currency_is_refused():
    with pytest.raises(UnsupportedCurrencyError):
        FixtureProvider().search(make_filters(currency="USD"))


def test_prices_load_as_exact_decimals(montreal_hotels):
    prices = {hotel.id: hotel.price_per_night for hotel in montreal_hotels}

    assert prices["mtl-002"] == Decimal("200.00")
    assert prices["mtl-005"] == Decimal("200.50")


def test_dataset_has_the_planned_eval_cases(montreal_hotels):
    """The data is built on purpose for later evals; this guards that design against edits."""
    matches = []
    for hotel in montreal_hotels:
        if (
            hotel.area == "Old Montreal"
            and "gym" in hotel.amenities
            and "quiet" in hotel.tags
            and hotel.price_per_night <= Decimal("200")
        ):
            matches.append(hotel.id)

    # 001, 002 (exactly 200.00) and 003. Near misses: 004 has no gym, 005 costs 200.50.
    assert sorted(matches) == ["mtl-001", "mtl-002", "mtl-003"]


def test_bad_record_fails_at_load_time(tmp_path):
    bad_file = tmp_path / "hotels.json"
    bad_file.write_text(json.dumps([{"id": "x", "name": "Missing most fields"}]))

    with pytest.raises(ValidationError):
        FixtureProvider(path=bad_file)


def test_mixed_currency_file_fails_at_load_time(tmp_path):
    hotel = {
        "id": "x",
        "name": "Dollar Hotel",
        "city": "Montreal",
        "area": "Downtown",
        "price_per_night": "100.00",
        "currency": "USD",
        "rating": 4.0,
        "amenities": [],
        "description": "Priced in the wrong currency.",
    }
    bad_file = tmp_path / "hotels.json"
    bad_file.write_text(json.dumps([hotel]))

    with pytest.raises(ValueError, match="USD"):
        FixtureProvider(path=bad_file)
