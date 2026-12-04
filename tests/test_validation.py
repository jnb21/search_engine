from datetime import date

from hotel_agent.models import SearchFilters
from hotel_agent.validation import check_filters

TODAY = date(2026, 12, 3)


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


def test_valid_filters_have_no_errors():
    assert check_filters(make_filters(max_price_per_night="200"), TODAY) == []


def test_check_in_today_is_allowed():
    filters = make_filters(check_in="2026-12-03", check_out="2026-12-04")

    assert check_filters(filters, TODAY) == []


def test_zero_guests_is_an_error():
    errors = check_filters(make_filters(guests=0), TODAY)

    assert len(errors) == 1
    assert "guests" in errors[0]


def test_non_positive_price_is_an_error():
    errors = check_filters(make_filters(max_price_per_night="0"), TODAY)

    assert len(errors) == 1
    assert "max_price_per_night" in errors[0]


def test_check_out_must_be_after_check_in():
    same_day = make_filters(check_in="2026-12-11", check_out="2026-12-11")
    reversed_dates = make_filters(check_in="2026-12-13", check_out="2026-12-11")

    assert "check_out" in check_filters(same_day, TODAY)[0]
    assert "check_out" in check_filters(reversed_dates, TODAY)[0]


def test_check_in_in_the_past_is_an_error():
    errors = check_filters(make_filters(check_in="2026-12-01", check_out="2026-12-05"), TODAY)

    assert len(errors) == 1
    assert "before today" in errors[0]


def test_all_errors_are_reported_together():
    filters = make_filters(
        guests=0,
        max_price_per_night="-5",
        check_in="2026-12-01",
        check_out="2026-11-30",
    )

    assert len(check_filters(filters, TODAY)) == 4


def test_area_with_its_center_is_valid():
    filters = make_filters(area="Old Montreal", area_latitude=45.507, area_longitude=-73.554)

    assert check_filters(filters, TODAY) == []


def test_area_without_a_center_is_valid():
    assert check_filters(make_filters(area="Old Montreal"), TODAY) == []


def test_half_a_center_is_an_error():
    errors = check_filters(make_filters(area="Old Montreal", area_latitude=45.5), TODAY)

    assert errors == ["area_latitude and area_longitude must both be set or both be null."]


def test_out_of_range_coordinates_are_errors():
    filters = make_filters(area="Somewhere", area_latitude=95, area_longitude=-200)

    assert len(check_filters(filters, TODAY)) == 2


def test_center_without_an_area_is_an_error():
    filters = make_filters(area_latitude=45.507, area_longitude=-73.554)

    assert "without an area name" in check_filters(filters, TODAY)[0]
