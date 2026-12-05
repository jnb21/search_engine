import json
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from hotel_agent.models import SearchFilters
from hotel_agent.providers.base import ProviderError, UnknownCityError
from hotel_agent.providers.liteapi import FACILITY_AMENITIES, LiteAPIProvider, _plain_text

DATA = Path(__file__).parent / "data" / "liteapi"


def load(name):
    return json.loads((DATA / name).read_text())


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


class FakeLiteAPI:
    """Serves saved real responses and records every request, so tests need no network."""

    def __init__(self, rates=None, status_codes=None, area_hotels=None):
        self.requests = []
        self.rates = rates if rates is not None else load("rates_montreal_2_nights.json")
        self.status_codes = status_codes or {}
        self.area_hotels = area_hotels or []
        self.places = load("places_old_montreal.json")

    def handle(self, request):
        self.requests.append(request)
        path = request.url.path.removeprefix("/v3.0")
        status = self.status_codes.get(path, 200)
        if status != 200:
            return httpx.Response(status, json={"error": {"code": status}})
        if path == "/data/cities":
            return httpx.Response(200, json=load("cities_CA.json"))
        if path == "/data/places":
            return httpx.Response(200, json=self.places)
        if path == "/data/hotels" and "placeId" in request.url.params:
            return httpx.Response(200, json=load("hotels_by_place_old_montreal.json"))
        if path == "/data/hotels" and "latitude" in request.url.params:
            return httpx.Response(200, json={"data": self.area_hotels})
        if path == "/data/hotels":
            return httpx.Response(200, json=load("hotels_montreal.json"))
        if path == "/hotels/rates":
            return httpx.Response(200, json=self.rates)
        return httpx.Response(404)

    def provider(self):
        return LiteAPIProvider("sand_test_key", transport=httpx.MockTransport(self.handle))


def by_id(hotels):
    result = {}
    for hotel in hotels:
        result[hotel.id] = hotel
    return result


# --- Requests ---


def test_search_makes_three_requests_with_the_key_header():
    fake = FakeLiteAPI()

    fake.provider().search(make_filters())

    paths = []
    for request in fake.requests:
        paths.append(request.url.path)
        assert request.headers["X-API-Key"] == "sand_test_key"
    assert paths == ["/v3.0/data/cities", "/v3.0/data/hotels", "/v3.0/hotels/rates"]


def test_hotels_request_uses_liteapis_spelling_of_the_city():
    fake = FakeLiteAPI()

    fake.provider().search(make_filters(city="montreal"))

    hotels_request = fake.requests[1]
    assert hotels_request.url.params["cityName"] == "Montréal"  # LiteAPI's spelling, with accent
    assert hotels_request.url.params["countryCode"] == "CA"


def test_rates_request_body():
    fake = FakeLiteAPI()

    fake.provider().search(make_filters(guests=3, currency="CAD"))

    body = json.loads(fake.requests[2].content)
    assert body["hotelIds"] == ["lp21ff5", "lpd02da", "lp325c9", "lp9667c"]
    assert body["checkin"] == "2026-12-11"
    assert body["checkout"] == "2026-12-13"
    assert body["currency"] == "CAD"
    assert body["occupancies"] == [{"adults": 3}]
    assert body["maxRatesPerHotel"] == 1
    assert body["limit"] == 4  # one per hotel sent, not LiteAPI's default of 200


def test_city_list_is_fetched_once_per_country():
    fake = FakeLiteAPI()
    provider = fake.provider()

    provider.search(make_filters())
    provider.search(make_filters())

    city_requests = 0
    for request in fake.requests:
        if request.url.path.endswith("/data/cities"):
            city_requests += 1
    assert city_requests == 1


def test_unknown_city_raises():
    with pytest.raises(UnknownCityError, match="Atlantis"):
        FakeLiteAPI().provider().search(make_filters(city="Atlantis"))


# --- Mapping real responses to Hotel ---


def test_hotels_without_a_rate_are_left_out():
    hotels = by_id(FakeLiteAPI().provider().search(make_filters()))

    # lp325c9 (Le Square Phillips) has no rate for these dates in the saved response.
    assert sorted(hotels) == ["lp21ff5", "lp9667c", "lpd02da"]


def test_price_is_the_stay_total_divided_by_nights():
    rates = load("rates_montreal_2_nights.json")
    total = None
    for row in rates["data"]:
        if row["hotelId"] == "lp21ff5":
            total = Decimal(str(row["roomTypes"][0]["offerRetailRate"]["amount"]))

    hotel = by_id(FakeLiteAPI(rates=rates).provider().search(make_filters()))["lp21ff5"]

    assert total is not None
    assert hotel.price_per_night == (total / 2).quantize(Decimal("0.01"))
    assert hotel.currency == "CAD"


def test_cheapest_offer_wins_when_there_are_several():
    rates = load("rates_montreal_2_nights.json")
    for row in rates["data"]:
        if row["hotelId"] == "lp21ff5":
            pricier = json.loads(json.dumps(row["roomTypes"][0]))
            pricier["offerRetailRate"]["amount"] = 9999
            row["roomTypes"].insert(0, pricier)

    hotel = by_id(FakeLiteAPI(rates=rates).provider().search(make_filters()))["lp21ff5"]

    assert hotel.price_per_night < Decimal("9999") / 2


def test_rating_out_of_10_becomes_out_of_5():
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp21ff5"]

    assert hotel.rating == 4.2  # LiteAPI: 8.4 / 10


def test_rating_0_means_unrated():
    # Hotel William Gray: rating 0 in LiteAPI, but 315 reviews. 0 means "no score".
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp9667c"]

    assert hotel.rating is None


def test_amenities_come_from_the_reviewed_facility_table():
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp21ff5"]

    # Hotel Bonaventure: rooftop pool, fitness centre, restaurant, bar, parking, wifi.
    for amenity in ["gym", "pool", "wifi", "parking", "restaurant", "bar"]:
        assert amenity in hotel.amenities


@pytest.mark.parametrize(
    "facility_id",
    [
        12115,  # No parking available
        12116,  # No onsite parking available
        973,  # Upper floors accessible by stairs only
        464,  # Screens / Barriers between staff and guests for safety
        484,  # Breakfast takeaway containers
        537,  # Free use of nearby fitness center
        180,  # Street parking
    ],
)
def test_keyword_traps_are_not_mapped(facility_id):
    assert facility_id not in FACILITY_AMENITIES


def test_variants_seen_outside_montreal_are_mapped():
    assert FACILITY_AMENITIES[1054] == "breakfast"  # Free breakfast, common in Tokyo
    assert FACILITY_AMENITIES[675] == "parking"  # Self parking (surcharge)


def test_area_is_unknown_and_address_is_kept():
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp21ff5"]

    assert hotel.area is None
    assert hotel.address == "900 rue De La Gauchetiere West"
    assert hotel.tags is None  # not checked yet, which is not the same as none


def test_description_is_plain_text():
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp21ff5"]

    assert "<" not in hotel.description
    assert hotel.description.startswith("Luxurious Accommodation in Montreal City Centre")
    assert len(hotel.description) <= 601


def test_plain_text_unescapes_and_truncates_at_a_word():
    assert _plain_text("<p>Caf&eacute; &amp; bar</p>") == "Café & bar"
    long_text = _plain_text("<p>" + "word " * 200 + "</p>")
    assert long_text.endswith("word…")


# --- Errors and empty answers ---


def test_no_availability_error_with_http_200_gives_no_hotels():
    rates = {"error": {"code": 2001, "message": "no availability found"}}

    assert FakeLiteAPI(rates=rates).provider().search(make_filters()) == []


def test_other_rates_error_with_http_200_raises():
    rates = {"error": {"code": 5000, "message": "internal"}}

    with pytest.raises(ProviderError, match="internal"):
        FakeLiteAPI(rates=rates).provider().search(make_filters())


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "key was rejected"), (429, "Rate limited"), (500, "returned an error \\(500\\)")],
)
def test_http_errors_become_provider_errors(status, expected):
    fake = FakeLiteAPI(status_codes={"/data/cities": status})

    with pytest.raises(ProviderError, match=expected):
        fake.provider().search(make_filters())


def test_network_failure_becomes_a_provider_error():
    def fail(request):
        raise httpx.ConnectError("no route to host")

    provider = LiteAPIProvider("sand_test_key", transport=httpx.MockTransport(fail))

    with pytest.raises(ProviderError, match="Could not reach"):
        provider.search(make_filters())


# --- Fetching around an area center ---

OLD_MONTREAL_CENTER = {"area": "Old Montreal", "area_latitude": 45.507, "area_longitude": -73.554}


def area_only_hotel():
    """A real hotel record, renamed: in the area but not in the city's first page."""
    hotel = load("hotels_montreal.json")["data"][3]  # Hotel William Gray, Old Montreal
    return dict(hotel, id="lp-area-only", name="Area-only Hotel")


def hotel_request_params(fake):
    params = []
    for request in fake.requests:
        if request.url.path.endswith("/data/hotels"):
            params.append(dict(request.url.params))
    return params


def test_no_area_center_means_no_radius_request():
    fake = FakeLiteAPI()

    fake.provider().search(make_filters(area="Old Montreal"))  # area name only

    assert len(hotel_request_params(fake)) == 1


def test_area_center_adds_a_1_km_radius_request():
    fake = FakeLiteAPI(area_hotels=[area_only_hotel()])

    fake.provider().search(make_filters(**OLD_MONTREAL_CENTER))

    radius_request = hotel_request_params(fake)[1]
    assert radius_request["latitude"] == "45.507"
    assert radius_request["longitude"] == "-73.554"
    assert radius_request["radius"] == "1000"


def test_area_hotels_come_first_and_duplicates_are_removed():
    duplicate = load("hotels_montreal.json")["data"][0]  # also in the city list
    fake = FakeLiteAPI(area_hotels=[area_only_hotel(), duplicate])

    fake.provider().search(make_filters(**OLD_MONTREAL_CENTER))

    priced_ids = json.loads(fake.requests[-1].content)["hotelIds"]
    assert priced_ids == ["lp-area-only", "lp21ff5", "lpd02da", "lp325c9", "lp9667c"]


def test_far_away_center_is_ignored():
    # Claude gave Paris coordinates for a Montreal area: don't search around Paris.
    fake = FakeLiteAPI(area_hotels=[area_only_hotel()])

    fake.provider().search(
        make_filters(area="Old Montreal", area_latitude=48.857, area_longitude=2.352)
    )

    assert len(hotel_request_params(fake)) == 1


def test_hotels_keep_their_coordinates():
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp9667c"]

    assert (hotel.latitude, hotel.longitude) == (45.50729, -73.553391)


# --- Locating an area (place lookup) ---


def test_locate_area_uses_the_place_lookup_then_the_free_hotel_search():
    fake = FakeLiteAPI()

    center = fake.provider().locate_area(make_filters(area="Old Montreal"))

    assert center == (45.507453399999996, -73.5544177)  # real Google Places answer
    places_request, hotels_request = fake.requests
    assert places_request.url.params["textQuery"] == "Old Montreal, Montreal, CA"
    assert hotels_request.url.params["placeId"] == "ChIJaUt_UVYayUwR04gVUdW9LhU"


def test_locate_area_is_cached_per_area_city_and_country():
    fake = FakeLiteAPI()
    provider = fake.provider()

    provider.locate_area(make_filters(area="Old Montreal"))
    provider.locate_area(make_filters(area="old montréal"))  # same area, different spelling

    assert len(fake.requests) == 2  # one lookup only: the second call is free


def test_no_area_means_no_lookup():
    fake = FakeLiteAPI()

    assert fake.provider().locate_area(make_filters()) is None
    assert fake.requests == []


def test_unknown_place_gives_none():
    fake = FakeLiteAPI()
    fake.places = {"data": []}

    assert fake.provider().locate_area(make_filters(area="Nowhere Land")) is None


# --- Live: the real sandbox (free). Run with `uv run --env-file .env pytest -m live` ---


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("LITEAPI_KEY"), reason="LITEAPI_KEY is not set")
def test_live_montreal_search():
    check_in = date.today() + timedelta(days=30)
    filters = make_filters(
        check_in=check_in.isoformat(), check_out=(check_in + timedelta(days=2)).isoformat()
    )

    hotels = LiteAPIProvider(os.environ["LITEAPI_KEY"]).search(filters)

    assert len(hotels) > 10
    for hotel in hotels:
        assert hotel.currency == "CAD"
        assert hotel.price_per_night > 0
        assert hotel.rating is None or 0 < hotel.rating <= 5


def test_photo_is_the_real_main_photo_over_https():
    hotel = by_id(FakeLiteAPI().provider().search(make_filters()))["lp21ff5"]

    assert hotel.photo_url == "https://static.cupid.travel/hotels/149128890.jpg"


@pytest.mark.parametrize("url", ["http://example.com/a.jpg", "javascript:alert(1)", "", None])
def test_non_https_photos_are_dropped(url):
    from hotel_agent.providers.liteapi import _https_url

    assert _https_url(url) is None
