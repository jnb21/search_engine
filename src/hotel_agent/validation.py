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

    return errors
