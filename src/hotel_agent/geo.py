"""Distances on the Earth's surface, for matching hotels to a requested area by radius."""

import math

# A hotel within this distance of the area's center counts as "in the area".
# Why 1 km: Hotel Bonaventure (Downtown) is ~1.3 km from Old Montreal's center, so 1.5 km
# would count it as Old Montreal. 1 km is also the smallest radius LiteAPI accepts.
AREA_RADIUS_KM = 1.0

EARTH_RADIUS_KM = 6371.0


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance (haversine formula), accurate to well under 1% at city scale."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


# Claude's area center is trusted only within this distance of where the city's hotels are.
MAX_CENTER_OFFSET_KM = 30.0


def center_is_plausible(
    latitude: float, longitude: float, hotel_positions: list[tuple[float, float]]
) -> bool:
    """Guard against a wrong area center: it must be near the median position of the hotels.

    The median, not the mean, so a few mislocated hotels cannot drag the reference point.
    With no hotel positions there is nothing to compare against, so the center is not trusted.
    """
    if not hotel_positions:
        return False
    latitudes = sorted(position[0] for position in hotel_positions)
    longitudes = sorted(position[1] for position in hotel_positions)
    middle = len(hotel_positions) // 2
    median = (latitudes[middle], longitudes[middle])
    return distance_km(latitude, longitude, *median) <= MAX_CENTER_OFFSET_KM
