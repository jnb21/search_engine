"""A provider backed by the LiteAPI hotel API (docs: docs.nuitee.com).

One search makes up to three requests:
1. GET /data/cities: find LiteAPI's exact spelling of the city ("Montréal", not "Montreal").
   LiteAPI needs an exact match, so this is matched accent-insensitively and cached per country.
2. GET /data/hotels: static data (name, address, rating, facilities, description).
3. POST /hotels/rates: live prices for the dates. Hotels without a rate are unavailable and dropped.

Facts checked against real sandbox responses (tests/data/liteapi/):
- offerRetailRate is the total for the stay (1 night 133.77, 2 nights 302), so we divide by nights.
- rating is out of 10; 0 means "no score" (seen on hotels with 300+ reviews), so it maps to None.
"""

from decimal import ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
from typing import Any

import httpx

from hotel_agent.geo import AREA_RADIUS_KM, center_is_plausible
from hotel_agent.models import AMENITIES, Amenity, Hotel, SearchFilters, normalize_place_name
from hotel_agent.providers.base import ProviderError, UnknownCityError

BASE_URL = "https://api.liteapi.travel/v3.0"
# Measured on the sandbox: the rates request takes ~9-13 s whatever the batch size (it waits on
# suppliers), and 1,000 hotels adds ~2 s over 50. 1,000 covers all of Montreal (865 hotels) and
# the first 1,000 of Paris (4,988). LiteAPI's own maximum is 5,000.
HOTEL_LIMIT = 1000
RATES_TIMEOUT_SECONDS = 10  # LiteAPI recommends 6-12 s and caps it at 30
HTTP_TIMEOUT_SECONDS = 30
NO_AVAILABILITY_CODE = 2001  # returned with HTTP 200 when no hotel has a rate
DESCRIPTION_MAX_CHARS = 600
AREA_RADIUS_METERS = int(AREA_RADIUS_KM * 1000)  # LiteAPI's minimum radius is 1000 m

# LiteAPI facility id -> our amenity word, reviewed by hand against the FULL list in
# GET /data/facilities (820 names), not only what one city's hotels use: a Montreal-only review
# missed "Free breakfast" (1054) and "Self parking (surcharge)" (675), common in Tokyo.
# Not by keyword: keywords would map "No parking available" to parking, "Upper floors accessible
# by stairs only" to accessible, "Screens / Barriers" to bar and "Thin carpet" to pets.
# Rule: map a facility only if it says the amenity exists at the hotel. Left out: negatives,
# nearby/off-site facilities, accessories (pool toys), hot tubs, snack bars, street parking.
FACILITY_AMENITIES: dict[int, Amenity] = {
    # gym: on-site fitness only
    11: "gym",  # Fitness center
    492: "gym",  # Fitness facilities
    723: "gym",  # 24-hour fitness facilities
    757: "gym",  # Fitness facilities (surcharge)
    1725: "gym",  # Fitness facilities
    6848: "gym",  # Fitness facilities (surcharge)
    942: "gym",  # Wheelchair-accessible fitness center
    # pool
    301: "pool",  # Swimming pool
    103: "pool",  # Indoor pool
    104: "pool",  # Outdoor pool
    120: "pool",  # Outdoor pool - seasonal
    192: "pool",  # Rooftop pool
    194: "pool",  # Pool with view
    195: "pool",  # Heated pool
    196: "pool",  # Salt-water pool
    122: "pool",  # Indoor pool - seasonal
    193: "pool",  # Infinity pool
    197: "pool",  # Plunge pool
    781: "pool",  # 24-hour pool access
    830: "pool",  # Natural pool
    832: "pool",  # Indoor/outdoor pool
    835: "pool",  # Exercise/lap pool
    837: "pool",  # Shared/communal pool
    941: "pool",  # Wheelchair-accessible pool
    1097: "pool",  # Number of outdoor pools - 1
    1253: "pool",  # Number of indoor pools - 4
    8995: "pool",  # Number of indoor pools - 4
    9020: "pool",  # Number of outdoor pools - 1
    11199: "pool",  # Number of indoor pools - 12
    11469: "pool",  # Number of outdoor pools - 14
    # spa: a spa, not just a sauna or massages
    54: "spa",  # Spa/wellness center
    236: "spa",  # Spa/wellness center services
    557: "spa",  # Full-service spa
    1102: "spa",  # Full-service spa
    244: "spa",  # Spa/wellness center services
    940: "spa",  # Wheelchair-accessible spa
    # wifi
    47: "wifi",  # WiFi available
    107: "wifi",  # Free WiFi
    164: "wifi",  # Paid WiFi
    775: "wifi",  # Free WiFi (limited) duration
    # parking
    2: "parking",  # Parking
    46: "parking",  # Free Parking
    52: "parking",  # Valet parking
    161: "parking",  # Private parking
    181: "parking",  # Parking garage
    184: "parking",  # Accessible parking
    859: "parking",  # Secured parking
    590: "parking",  # Wheelchair accessible parking
    604: "parking",  # RV, bus, truck parking
    605: "parking",  # Long-term parking
    628: "parking",  # Parking (limited spaces)
    674: "parking",  # Free self parking
    675: "parking",  # Self parking (surcharge)
    676: "parking",  # Free valet parking
    715: "parking",  # Free long-term parking
    716: "parking",  # Long-term parking (surcharge)
    717: "parking",  # Free RV, bus, truck parking
    718: "parking",  # RV, bus, truck parking (surcharge)
    857: "parking",  # Covered parking
    936: "parking",  # Wheelchair-accessible van parking
    2493: "parking",  # Long-term parking (surcharge)
    2742: "parking",  # Long-term parking
    # breakfast: breakfast is served, not just "takeaway containers"
    519: "breakfast",  # Breakfast available (surcharge)
    529: "breakfast",  # Free breakfast
    729: "breakfast",  # Free continental breakfast
    730: "breakfast",  # Free buffet breakfast
    731: "breakfast",  # Free cooked-to-order breakfast
    732: "breakfast",  # Free English breakfast
    24: "breakfast",  # Continental breakfast
    43: "breakfast",  # Breakfast in the room
    733: "breakfast",  # Free full breakfast
    756: "breakfast",  # Free breakfast to go
    780: "breakfast",  # Free breakfast (local cuisine)
    923: "breakfast",  # Free Korean breakfast
    924: "breakfast",  # Free Japanese breakfast
    925: "breakfast",  # Free Taiwanese breakfast
    926: "breakfast",  # Free Cantonese breakfast
    987: "breakfast",  # Vegetarian breakfast available
    1054: "breakfast",  # Free breakfast (a different id from 529; seen on 14 Tokyo hotels)
    12112: "breakfast",  # Good Breakfast
    # restaurant
    3: "restaurant",  # Restaurant
    115: "restaurant",  # Restaurant - ala carte
    116: "restaurant",  # Restaurant - buffet
    944: "restaurant",  # Wheelchair-accessible on-site restaurant
    11443: "restaurant",  # Number of restaurants - 19
    # bar: not snack bars, barber shops or "Screens / Barriers"
    7: "bar",  # Bar
    1130: "bar",  # Number of bars/lounges - 1
    9031: "bar",  # Number of bars/lounges - 1
    11265: "bar",  # Number of bars/lounges - 9
    199: "bar",  # Pool bar
    1123: "bar",  # Number of poolside bars - 1
    9565: "bar",  # Number of poolside bars - 1
    11222: "bar",  # Number of poolside bars - 10
    1221: "bar",  # Number of beach bars - 7
    9062: "bar",  # Number of beach bars - 7
    11442: "bar",  # Number of beach bars - 20
    1956: "bar",  # Number of swim-up bars - 2
    9209: "bar",  # Number of swim-up bars - 2
    11519: "bar",  # Number of swim-up bars - 2
    # pet_friendly
    4: "pet_friendly",  # Pets allowed
    217: "pet_friendly",  # Pet basket
    218: "pet_friendly",  # Pet bowls
    956: "pet_friendly",  # Dog exercise area
    957: "pet_friendly",  # Pet-sitting services
    958: "pet_friendly",  # Pet grooming services
    2293: "pet_friendly",  # Pet-sitting services
    2455: "pet_friendly",  # Pet grooming services
    # accessible: the stay itself, not only the parking
    25: "accessible",  # Facilities for disabled guests
    185: "accessible",  # Wheelchair accessible
    588: "accessible",  # Accessible bathroom (in select rooms)
    591: "accessible",  # In-room accessibility (in select rooms)
    # kitchen
    141: "kitchen",  # Shared kitchen
    # air_conditioning
    109: "air_conditioning",  # Air conditioning
}


class LiteAPIProvider:
    """Real hotels and live prices from LiteAPI. Pass `transport` in tests to avoid the network."""

    def __init__(
        self,
        api_key: str,
        guest_nationality: str = "CA",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=BASE_URL,
            headers={"X-API-Key": api_key},
            timeout=HTTP_TIMEOUT_SECONDS,
            transport=transport,
        )
        self._guest_nationality = guest_nationality
        self._cities_by_country: dict[str, list[str]] = {}
        self._area_centers: dict[tuple[str, str, str], tuple[float, float] | None] = {}

    def locate_area(self, filters: SearchFilters) -> tuple[float, float] | None:
        """Exact center of the requested area, from LiteAPI's place lookup (Google Places).

        Costs one paid request ($0.01): the text search that turns "Old Montreal, Montréal, CA"
        into a placeId. The coordinates then come free with GET /data/hotels?placeId=.
        Cached per (area, city, country) for the life of this provider.
        """
        if filters.area is None:
            return None
        key = (
            normalize_place_name(filters.area),
            normalize_place_name(filters.city),
            filters.country_code,
        )
        if key not in self._area_centers:
            self._area_centers[key] = self._look_up_area(filters)
        return self._area_centers[key]

    def _look_up_area(self, filters: SearchFilters) -> tuple[float, float] | None:
        query = f"{filters.area}, {filters.city}, {filters.country_code}"
        places = self._request("GET", "/data/places", params={"textQuery": query}).get("data")
        if not places:
            return None

        body = self._request(
            "GET", "/data/hotels", params={"placeId": places[0]["placeId"], "limit": 1}
        )
        location = (body.get("place") or {}).get("location") or {}
        latitude, longitude = location.get("latitude"), location.get("longitude")
        if latitude is None or longitude is None:
            return None
        return latitude, longitude

    def search(self, filters: SearchFilters) -> list[Hotel]:
        city = self._resolve_city(filters.country_code, filters.city)

        city_body = self._request(
            "GET",
            "/data/hotels",
            params={"countryCode": filters.country_code, "cityName": city, "limit": HOTEL_LIMIT},
        )
        raw_hotels = city_body.get("data") or []
        if not raw_hotels:
            return []

        # With an area center, also fetch the hotels around it, so hotels in the area are
        # considered even when they are not among the city's first HOTEL_LIMIT.
        center = _plausible_center(filters, raw_hotels)
        if center is not None:
            area_body = self._request(
                "GET",
                "/data/hotels",
                params={
                    "latitude": center[0],
                    "longitude": center[1],
                    "radius": AREA_RADIUS_METERS,
                    "limit": HOTEL_LIMIT,
                },
            )
            raw_hotels = _merge_by_id(area_body.get("data") or [], raw_hotels)

        totals = self._cheapest_totals(raw_hotels, filters)
        nights = (filters.check_out - filters.check_in).days

        hotels = []
        for raw in raw_hotels:
            total = totals.get(raw["id"])
            if total is None:
                continue  # no rate for these dates: unavailable
            hotels.append(_to_hotel(raw, total, nights, filters.currency))
        return hotels

    def _resolve_city(self, country_code: str, city: str) -> str:
        """Return LiteAPI's own spelling of the city, matching accent- and case-insensitively."""
        if country_code not in self._cities_by_country:
            body = self._request("GET", "/data/cities", params={"countryCode": country_code})
            names = []
            for entry in body.get("data") or []:
                names.append(entry["city"])
            self._cities_by_country[country_code] = names

        wanted = normalize_place_name(city)
        for name in self._cities_by_country[country_code]:
            if normalize_place_name(name) == wanted:
                return name
        raise UnknownCityError(f"LiteAPI has no city named {city!r} in {country_code}.")

    def _cheapest_totals(
        self, raw_hotels: list[dict[str, Any]], filters: SearchFilters
    ) -> dict[str, Decimal]:
        """hotel id -> cheapest total price for the stay, in the requested currency."""
        hotel_ids = []
        for raw in raw_hotels:
            hotel_ids.append(raw["id"])

        body = self._request(
            "POST",
            "/hotels/rates",
            json={
                "hotelIds": hotel_ids,
                "checkin": filters.check_in.isoformat(),
                "checkout": filters.check_out.isoformat(),
                "currency": filters.currency,
                "guestNationality": self._guest_nationality,
                "occupancies": [{"adults": filters.guests}],
                "maxRatesPerHotel": 1,
                "limit": len(hotel_ids),  # the default (200) would silently drop the rest
                "timeout": RATES_TIMEOUT_SECONDS,
            },
        )

        # LiteAPI can answer HTTP 200 with an error object instead of data.
        error = body.get("error")
        if error:
            if error.get("code") == NO_AVAILABILITY_CODE:
                return {}
            raise ProviderError(f"LiteAPI rates error: {error.get('message') or error}")

        totals: dict[str, Decimal] = {}
        for row in body.get("data") or []:
            for offer in row.get("roomTypes") or []:
                price = offer.get("offerRetailRate") or {}
                if price.get("currency") != filters.currency or price.get("amount") is None:
                    continue
                amount = Decimal(str(price["amount"]))
                hotel_id = row["hotelId"]
                if hotel_id not in totals or amount < totals[hotel_id]:
                    totals[hotel_id] = amount
        return totals

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as error:
            raise ProviderError("LiteAPI did not respond in time.") from error
        except httpx.TransportError as error:
            raise ProviderError(
                "Could not reach LiteAPI. Check your internet connection."
            ) from error

        if response.status_code in (401, 403):
            raise ProviderError("The LiteAPI key was rejected. Check LITEAPI_KEY in .env.")
        if response.status_code == 429:
            raise ProviderError("Rate limited by LiteAPI. Wait a moment and try again.")
        if response.status_code >= 400:
            raise ProviderError(f"LiteAPI returned an error ({response.status_code}).")
        return response.json()


def _plausible_center(
    filters: SearchFilters, raw_hotels: list[dict[str, Any]]
) -> tuple[float, float] | None:
    """Claude's area center if it is near the city's hotels, else None (don't search there)."""
    latitude, longitude = filters.area_latitude, filters.area_longitude
    if latitude is None or longitude is None:
        return None
    if not center_is_plausible(latitude, longitude, _positions(raw_hotels)):
        return None
    return latitude, longitude


def _positions(raw_hotels: list[dict[str, Any]]) -> list[tuple[float, float]]:
    positions = []
    for raw in raw_hotels:
        if raw.get("latitude") is not None and raw.get("longitude") is not None:
            positions.append((raw["latitude"], raw["longitude"]))
    return positions


def _merge_by_id(first: list[dict[str, Any]], second: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`first` then `second`, skipping hotels already seen."""
    merged = []
    seen = set()
    for raw in first + second:
        if raw["id"] not in seen:
            seen.add(raw["id"])
            merged.append(raw)
    return merged


def _to_hotel(raw: dict[str, Any], total: Decimal, nights: int, currency: str) -> Hotel:
    per_night = (total / nights).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return Hotel(
        id=raw["id"],
        name=raw["name"],
        city=raw["city"],
        area=None,  # LiteAPI has no neighbourhood data; the area check may fill it in
        address=raw.get("address") or None,
        latitude=raw.get("latitude"),
        longitude=raw.get("longitude"),
        photo_url=_https_url(raw.get("main_photo")),
        price_per_night=per_night,
        currency=currency,
        rating=_rating_out_of_5(raw.get("rating")),
        amenities=_amenities(raw.get("facilityIds") or []),
        tags=None,  # not checked: soft traits come from the stage 7 tagger
        description=_plain_text(raw.get("hotelDescription") or ""),
    )


def _https_url(url: object) -> str | None:
    """Only https URLs reach the browser: no mixed content, no javascript: or data: tricks."""
    if isinstance(url, str) and url.startswith("https://"):
        return url
    return None


def _rating_out_of_5(rating: float | None) -> float | None:
    """LiteAPI rates out of 10, and 0 means no score."""
    if not rating:
        return None
    return round(rating / 2, 1)


def _amenities(facility_ids: list[int]) -> list[Amenity]:
    found: set[Amenity] = set()
    for facility_id in facility_ids:
        amenity = FACILITY_AMENITIES.get(facility_id)
        if amenity is not None:
            found.add(amenity)
    # Keep the word list's order so output is stable.
    return sorted(found, key=AMENITIES.index)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain_text(html: str) -> str:
    """Strip tags, unescape entities, collapse spaces and cut at a word boundary."""
    extractor = _TextExtractor()
    extractor.feed(html)
    text = " ".join(" ".join(extractor.parts).split())
    if len(text) <= DESCRIPTION_MAX_CHARS:
        return text
    return text[:DESCRIPTION_MAX_CHARS].rsplit(" ", 1)[0] + "…"
