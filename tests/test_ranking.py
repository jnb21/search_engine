from decimal import Decimal

import pytest

from hotel_agent.models import Hotel, SearchFilters
from hotel_agent.providers.fixture import FixtureProvider
from hotel_agent.ranking import (
    TOP_N,
    UNRATED_RATING,
    passes_hard_filters,
    rank_hotels,
    score_hotel,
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


def make_hotel(**overrides):
    data = {
        "id": "h1",
        "name": "Test Hotel",
        "city": "Montreal",
        "area": "Downtown",
        "price_per_night": "150.00",
        "currency": "CAD",
        "rating": 4.0,
        "amenities": [],
        "tags": [],
        "description": "A test hotel.",
    }
    data.update(overrides)
    return Hotel.model_validate(data)


# --- Hard filters ---


def test_price_exactly_at_the_max_passes():
    hotel = make_hotel(price_per_night="200.00")

    assert passes_hard_filters(hotel, make_filters(max_price_per_night="200"))


def test_one_cent_over_the_max_fails():
    hotel = make_hotel(price_per_night="200.01")

    assert not passes_hard_filters(hotel, make_filters(max_price_per_night="200"))


def test_no_max_price_means_no_budget_filter():
    hotel = make_hotel(price_per_night="9999.00")

    assert passes_hard_filters(hotel, make_filters())


def test_missing_required_amenity_fails():
    hotel = make_hotel(amenities=["wifi"])

    assert not passes_hard_filters(hotel, make_filters(required_amenities=["gym"]))


def test_every_required_amenity_must_be_present():
    hotel = make_hotel(amenities=["gym", "wifi"])

    assert passes_hard_filters(hotel, make_filters(required_amenities=["gym", "wifi"]))
    assert not passes_hard_filters(hotel, make_filters(required_amenities=["gym", "pool"]))


# --- Scoring ---


def test_score_is_the_rating_when_nothing_else_is_asked():
    ranked = score_hotel(make_hotel(rating=4.2), make_filters())

    assert ranked.score == pytest.approx(4.2)
    assert ranked.matched_preferences == []
    assert ranked.area_matched is False


def test_each_matched_preference_adds_one():
    hotel = make_hotel(rating=4.0, tags=["quiet", "historic"])
    filters = make_filters(preferences=["quiet", "historic", "luxury"])

    ranked = score_hotel(hotel, filters)

    assert ranked.score == pytest.approx(6.0)
    assert ranked.matched_preferences == ["quiet", "historic"]


def test_duplicate_preferences_count_once():
    hotel = make_hotel(rating=4.0, tags=["quiet"])

    ranked = score_hotel(hotel, make_filters(preferences=["quiet", "quiet"]))

    assert ranked.score == pytest.approx(5.0)
    assert ranked.matched_preferences == ["quiet"]


@pytest.mark.parametrize("area", ["Old Montreal", "old montreal", "OLD MONTRÉAL", "Old-Montréal"])
def test_area_match_ignores_case_accents_and_hyphens(area):
    hotel = make_hotel(rating=4.0, area="Old Montreal")

    ranked = score_hotel(hotel, make_filters(area=area))

    assert ranked.area_matched is True
    assert ranked.score == pytest.approx(5.0)


def test_no_area_requested_gives_no_area_bonus():
    ranked = score_hotel(make_hotel(rating=4.0, area="Old Montreal"), make_filters())

    assert ranked.area_matched is False
    assert ranked.score == pytest.approx(4.0)


# --- Order ---


def ids(ranked_hotels):
    result = []
    for ranked in ranked_hotels:
        result.append(ranked.hotel.id)
    return result


def test_higher_score_comes_first():
    hotels = [make_hotel(id="low", rating=3.0), make_hotel(id="high", rating=4.5)]

    assert ids(rank_hotels(hotels, make_filters())) == ["high", "low"]


def test_equal_score_goes_to_the_cheaper_hotel():
    hotels = [
        make_hotel(id="a", rating=4.0, price_per_night="180.00"),
        make_hotel(id="b", rating=4.0, price_per_night="120.00"),
    ]

    assert ids(rank_hotels(hotels, make_filters())) == ["b", "a"]


def test_equal_score_and_price_goes_to_the_lower_id():
    hotels = [make_hotel(id="mtl-009"), make_hotel(id="mtl-002")]

    assert ids(rank_hotels(hotels, make_filters())) == ["mtl-002", "mtl-009"]


def test_hotels_failing_hard_filters_are_removed():
    hotels = [
        make_hotel(id="cheap", price_per_night="100.00"),
        make_hotel(id="pricey", price_per_night="300.00", rating=5.0),
    ]

    assert ids(rank_hotels(hotels, make_filters(max_price_per_night="200"))) == ["cheap"]


def test_limit_is_respected():
    hotels = []
    for number in range(10):
        hotels.append(make_hotel(id=f"h{number}"))

    assert len(rank_hotels(hotels, make_filters())) == TOP_N
    assert len(rank_hotels(hotels, make_filters(), limit=3)) == 3


def test_fewer_hotels_than_the_limit_returns_them_all():
    hotels = [make_hotel(id="a"), make_hotel(id="b")]

    assert len(rank_hotels(hotels, make_filters())) == 2


def test_no_hotels_gives_an_empty_list():
    assert rank_hotels([], make_filters()) == []


# --- End to end on the real dataset ---


def test_example_query_on_the_fixture_dataset():
    """'A quiet hotel in Old Montreal under $200 with a gym.'

    001 scores 6.6. 003 and 002 tie at 6.4 (003 is cheaper). 008 and 017 tie at 5.5 (008 is
    cheaper). Excluded: 004 (no gym), 005 (200.50), 012 (210). 006 (5.2) misses the top 5.
    """
    filters = make_filters(
        area="Old Montreal",
        max_price_per_night="200",
        required_amenities=["gym"],
        preferences=["quiet"],
    )
    hotels = FixtureProvider().search(filters)

    ranked = rank_hotels(hotels, filters)

    assert ids(ranked) == ["mtl-001", "mtl-003", "mtl-002", "mtl-008", "mtl-017"]
    assert ranked[0].score == pytest.approx(6.6)
    assert ranked[2].hotel.price_per_night == Decimal("200.00")


# --- Hotels from sources without area or rating data (LiteAPI) ---


def test_hotel_without_an_area_gets_no_area_bonus():
    ranked = score_hotel(make_hotel(rating=4.0, area=None), make_filters(area="Old Montreal"))

    assert ranked.area_matched is False
    assert ranked.score == pytest.approx(4.0)


def test_unrated_hotel_starts_at_zero():
    ranked = score_hotel(make_hotel(rating=None), make_filters())

    assert UNRATED_RATING == 0
    assert ranked.score == pytest.approx(0.0)


def test_unrated_hotel_earns_points_like_any_other():
    hotel = make_hotel(rating=None, area="Old Montreal", tags=["quiet", "historic"])
    filters = make_filters(area="Old Montreal", preferences=["quiet", "historic"])

    assert score_hotel(hotel, filters).score == pytest.approx(3.0)  # 0 + 2 preferences + area
