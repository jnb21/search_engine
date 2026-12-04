"""Checks on search filters that a JSON schema cannot express.

check_filters returns every problem at once, as plain sentences. In stage 3 the list goes back
to Claude as one tool error, so it can fix all of them in a single retry.
"""

from datetime import date

from hotel_agent.models import SearchFilters


def check_filters(filters: SearchFilters, today: date) -> list[str]:
    """Return a message for each rule the filters break. An empty list means they are valid.

    `today` is passed in rather than read from the clock, so tests are repeatable and code
    checks against the same date Claude was given.
    """
    errors = []

    if filters.guests <= 0:
        errors.append(f"guests must be at least 1, got {filters.guests}.")

    if filters.max_price_per_night is not None and filters.max_price_per_night <= 0:
        errors.append(f"max_price_per_night must be above 0, got {filters.max_price_per_night}.")

    if filters.check_out <= filters.check_in:
        errors.append(
            f"check_out ({filters.check_out}) must be after check_in ({filters.check_in})."
        )

    if filters.check_in < today:
        errors.append(f"check_in ({filters.check_in}) is before today ({today}).")

    latitude, longitude = filters.area_latitude, filters.area_longitude
    if (latitude is None) != (longitude is None):
        errors.append("area_latitude and area_longitude must both be set or both be null.")
    if latitude is not None and not -90 <= latitude <= 90:
        errors.append(f"area_latitude must be between -90 and 90, got {latitude}.")
    if longitude is not None and not -180 <= longitude <= 180:
        errors.append(f"area_longitude must be between -180 and 180, got {longitude}.")
    if latitude is not None and filters.area is None:
        errors.append("An area center was given without an area name.")

    return errors
