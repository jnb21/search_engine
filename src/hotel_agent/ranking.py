"""Deterministic filtering and ranking: the same hotels and filters always give the same order.

Hard filters remove hotels that break a requirement. A score orders the rest:
rating + 1 per matched preference + 1 if the area matches. Ties go to the cheaper hotel,
then the lower hotel id.
"""

from dataclasses import dataclass

from hotel_agent.geo import AREA_RADIUS_KM, distance_km
from hotel_agent.models import Hotel, Preference, SearchFilters, normalize_place_name

TOP_N = 5

# Kept as named constants so the evals in stage 6 can tune them.
PREFERENCE_WEIGHT = 1
AREA_WEIGHT = 1
# An unrated hotel starts at 0 and earns points like any other hotel (preferences, area).
# LiteAPI sends 0 for hotels with no score; we never present an unknown rating as good.
UNRATED_RATING = 0.0


@dataclass(frozen=True)
class RankedHotel:
    """A hotel plus how it scored, so every position in the ranking can be explained."""

    hotel: Hotel
    score: float
    matched_preferences: list[Preference]
    # True/False when an area was requested and we could tell; None when no area was requested
    # or there is no way to know (no area name and no coordinates). None earns no bonus.
    area_matched: bool | None
    # Distance from the requested area's center, when both coordinates are known.
    distance_km: float | None = None


def passes_hard_filters(hotel: Hotel, filters: SearchFilters) -> bool:
    """False if the hotel is over budget or missing any required amenity."""
    max_price = filters.max_price_per_night
    if max_price is not None and hotel.price_per_night > max_price:
        return False

    for amenity in filters.required_amenities:
        if amenity not in hotel.amenities:
            return False

    return True


def score_hotel(hotel: Hotel, filters: SearchFilters) -> RankedHotel:
    """Score one hotel. Does not apply the hard filters; rank_hotels does that first."""
    matched_preferences = []
    for preference in filters.preferences:
        # Skip repeats, so ["quiet", "quiet"] cannot earn the bonus twice.
        if hotel.tags and preference in hotel.tags and preference not in matched_preferences:
            matched_preferences.append(preference)

    area_matched, distance = _area_match(hotel, filters)

    rating = hotel.rating if hotel.rating is not None else UNRATED_RATING
    score = rating + PREFERENCE_WEIGHT * len(matched_preferences)
    if area_matched:
        score += AREA_WEIGHT

    return RankedHotel(
        hotel=hotel,
        score=score,
        matched_preferences=matched_preferences,
        area_matched=area_matched,
        distance_km=distance,
    )


def _area_match(hotel: Hotel, filters: SearchFilters) -> tuple[bool | None, float | None]:
    """Is the hotel in the requested area? By name when the hotel has one, else by distance."""
    if filters.area is None:
        return None, None

    distance = None
    center_lat, center_lon = filters.area_latitude, filters.area_longitude
    if (
        center_lat is not None
        and center_lon is not None
        and hotel.latitude is not None
        and hotel.longitude is not None
    ):
        distance = distance_km(center_lat, center_lon, hotel.latitude, hotel.longitude)

    if hotel.area is not None:
        return normalize_place_name(filters.area) == normalize_place_name(hotel.area), distance
    if distance is not None:
        return distance <= AREA_RADIUS_KM, distance
    return None, None


def rank_hotels(
    hotels: list[Hotel], filters: SearchFilters, limit: int = TOP_N
) -> list[RankedHotel]:
    """Drop hotels that fail the hard filters, score the rest and return the best `limit`."""
    candidates = []
    for hotel in hotels:
        if passes_hard_filters(hotel, filters):
            candidates.append(score_hotel(hotel, filters))

    candidates.sort(key=_sort_key)
    return candidates[:limit]


def _sort_key(ranked: RankedHotel):
    # Highest score first (hence the minus), then cheapest, then lowest id.
    return (-ranked.score, ranked.hotel.price_per_night, ranked.hotel.id)
