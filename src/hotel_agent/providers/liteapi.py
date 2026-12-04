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

# LiteAPI facility id -> our amenity word. Chosen by reading the names in GET /data/facilities,
# not by keyword: keywords would match "Screens / Barriers" as a bar, "Breakfast takeaway
# containers" as breakfast, "Thin carpet" as pets and "nearby fitness center" as an on-site gym.
FACILITY_AMENITIES: dict[int, Amenity] = {
    # gym: on-site fitness only
    11: "gym",  # Fitness center
    492: "gym",  # Fitness facilities
    723: "gym",  # 24-hour fitness facilities
    757: "gym",  # Fitness facilities (surcharge)
    1725: "gym",  # Fitness facilities
    6848: "gym",  # Fitness facilities (surcharge)
    # pool
    301: "pool",  # Swimming pool
    103: "pool",  # Indoor pool
    104: "pool",  # Outdoor pool
    120: "pool",  # Outdoor pool - seasonal
    192: "pool",  # Rooftop pool
    194: "pool",  # Pool with view
    195: "pool",  # Heated pool
    196: "pool",  # Salt-water pool
    # spa: a spa, not just a sauna or massages
    54: "spa",  # Spa/wellness center
    236: "spa",  # Spa/wellness center services
    557: "spa",  # Full-service spa
    1102: "spa",  # Full-service spa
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
    # breakfast: breakfast is served, not just "takeaway containers"
    519: "breakfast",  # Breakfast available (surcharge)
    529: "breakfast",  # Free breakfast
    729: "breakfast",  # Free continental breakfast
    730: "breakfast",  # Free buffet breakfast
    731: "breakfast",  # Free cooked-to-order breakfast
    732: "breakfast",  # Free English breakfast
    # restaurant
    3: "restaurant",  # Restaurant
    115: "restaurant",  # Restaurant - ala carte
    116: "restaurant",  # Restaurant - buffet
    944: "restaurant",  # Wheelchair-accessible on-site restaurant
    # bar: not snack bars, barber shops or "Screens / Barriers"
    7: "bar",  # Bar
    1130: "bar",  # Number of bars/lounges - 1
    # pet_friendly
    4: "pet_friendly",  # Pets allowed
    217: "pet_friendly",  # Pet basket
    218: "pet_friendly",  # Pet bowls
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

    def search(self, filters: SearchFilters) -> list[Hotel]:
        city = self._resolve_city(filters.country_code, filters.city)

        hotels_body = self._request(
            "GET",
            "/data/hotels",
            params={"countryCode": filters.country_code, "cityName": city, "limit": HOTEL_LIMIT},
        )
        raw_hotels = hotels_body.get("data") or []
        if not raw_hotels:
            return []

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


def _to_hotel(raw: dict[str, Any], total: Decimal, nights: int, currency: str) -> Hotel:
    per_night = (total / nights).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return Hotel(
        id=raw["id"],
        name=raw["name"],
        city=raw["city"],
        area=None,  # LiteAPI has no neighbourhood data; the area check may fill it in
        address=raw.get("address") or None,
        price_per_night=per_night,
        currency=currency,
        rating=_rating_out_of_5(raw.get("rating")),
        amenities=_amenities(raw.get("facilityIds") or []),
        tags=[],  # soft traits such as "quiet" come from the stage 7 tagger
        description=_plain_text(raw.get("hotelDescription") or ""),
    )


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
