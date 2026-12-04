from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from hotel_agent.models import (
    AMENITIES,
    PREFERENCES,
    Hotel,
    SearchFilters,
    normalize_place_name,
)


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


def test_minimal_filters_parse_with_defaults():
    filters = make_filters()

    assert filters.check_in == date(2026, 12, 11)
    assert filters.check_out == date(2026, 12, 13)
    assert filters.guests == 2
    assert filters.area is None
    assert filters.max_price_per_night is None
    assert filters.required_amenities == []
    assert filters.preferences == []


def test_price_is_decimal_and_exact():
    filters = make_filters(max_price_per_night="200.10")

    assert filters.max_price_per_night == Decimal("200.10")


def test_known_words_are_accepted():
    filters = make_filters(required_amenities=["gym", "wifi"], preferences=["quiet"])

    assert filters.required_amenities == ["gym", "wifi"]
    assert filters.preferences == ["quiet"]


def test_unknown_amenity_is_rejected():
    with pytest.raises(ValidationError):
        make_filters(required_amenities=["helipad"])


def test_unknown_preference_is_rejected():
    with pytest.raises(ValidationError):
        make_filters(preferences=["haunted"])


@pytest.mark.parametrize("currency", ["cad", "CA", "CADX", "$"])
def test_bad_currency_is_rejected(currency):
    with pytest.raises(ValidationError):
        make_filters(currency=currency)


def test_bad_date_is_rejected():
    with pytest.raises(ValidationError):
        make_filters(check_in="next weekend")


def test_extra_field_is_rejected():
    with pytest.raises(ValidationError):
        make_filters(stars=5)


def test_word_lists_match_the_literals():
    assert "gym" in AMENITIES
    assert "quiet" in PREFERENCES
    assert len(AMENITIES) == len(set(AMENITIES))
    assert len(PREFERENCES) == len(set(PREFERENCES))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Montreal", "montreal"),
        ("Montréal", "montreal"),
        ("  MONTRÉAL  ", "montreal"),
        ("Québec", "quebec"),
        ("Vieux   Montréal", "vieux montreal"),
        ("Vieux-Montréal", "vieux montreal"),
        ("Plateau Mont-Royal", "plateau mont royal"),
    ],
)
def test_normalize_place_name(raw, expected):
    assert normalize_place_name(raw) == expected


def test_hotel_rating_must_be_between_0_and_5():
    hotel = {
        "id": "h1",
        "name": "Test",
        "city": "Montreal",
        "area": "Downtown",
        "price_per_night": "150.00",
        "currency": "CAD",
        "rating": 5.5,
        "amenities": [],
        "description": "A test hotel.",
    }
    with pytest.raises(ValidationError):
        Hotel.model_validate(hotel)


@pytest.mark.parametrize("country_code", ["ca", "CAN", "C", "12"])
def test_bad_country_code_is_rejected(country_code):
    with pytest.raises(ValidationError):
        make_filters(country_code=country_code)


@pytest.mark.parametrize("area", ["", "   "])
def test_empty_area_means_no_area(area):
    assert make_filters(area=area).area is None


def test_empty_unsupported_requests_are_dropped():
    filters = make_filters(unsupported_requests=["", "EV charger", "  "])

    assert filters.unsupported_requests == ["EV charger"]


def test_empty_city_is_still_an_error():
    # Claude gets this back as a validation error and must name the city.
    with pytest.raises(ValidationError):
        make_filters(city="")
