"""Data contracts shared by every step: search filters, hotels and the word lists.

Models check shape (types, allowed words, formats). Rules that compare values, such as
check-out after check-in, live in validation.py.
"""

import unicodedata
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

# Fixed word lists. Claude may only pick from these, so the ranker can always match them.
Amenity = Literal[
    "gym",
    "pool",
    "spa",
    "wifi",
    "parking",
    "breakfast",
    "restaurant",
    "bar",
    "pet_friendly",
    "accessible",
    "kitchen",
    "air_conditioning",
]

Preference = Literal[
    "quiet",
    "romantic",
    "family_friendly",
    "business",
    "luxury",
    "budget_friendly",
    "historic",
    "modern",
    "near_transit",
    "nightlife",
]

AMENITIES: tuple[str, ...] = get_args(Amenity)
PREFERENCES: tuple[str, ...] = get_args(Preference)


def normalize_place_name(name: str) -> str:
    """Make city and area names comparable: "  MONTRÉAL " and "Montreal" both become "montreal".

    Strips accents, ignores case, treats hyphens as spaces ("Vieux-Montréal" matches
    "vieux montreal") and collapses runs of spaces.
    """
    # NFKD splits "é" into "e" plus a separate accent mark; dropping the marks leaves "e".
    decomposed = unicodedata.normalize("NFKD", name.replace("-", " "))
    letters = []
    for char in decomposed:
        if not unicodedata.combining(char):
            letters.append(char)
    without_accents = "".join(letters)
    return " ".join(without_accents.casefold().split())


# ISO 4217 code such as "CAD" or "USD".
CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]

# A name with at least one visible character; surrounding spaces are removed.
PlaceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# ISO 3166-1 alpha-2 code such as "CA" or "JP".
CountryCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]


class SearchFilters(BaseModel):
    """What the user asked for, as structured filters."""

    model_config = ConfigDict(extra="forbid")

    city: PlaceName
    country_code: CountryCode
    area: str | None = None
    # Approximate center of `area`, from Claude. Both None when there is no area or it is unknown.
    area_latitude: float | None = None
    area_longitude: float | None = None
    check_in: date
    check_out: date
    guests: int = 2
    max_price_per_night: Decimal | None = None
    currency: CurrencyCode
    required_amenities: list[Amenity] = Field(default_factory=list)
    preferences: list[Preference] = Field(default_factory=list)
    # Requirements with no matching amenity word ("EV charger"), shown to the user, never filtered.
    unsupported_requests: list[str] = Field(default_factory=list)

    @field_validator("area", mode="before")
    @classmethod
    def _empty_area_means_none(cls, value: object) -> object:
        # Found by the eval: Claude sometimes sends "" for "no area". Code treats any string as
        # a requested area, so "" would make every hotel look "outside the area".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("unsupported_requests", mode="before")
    @classmethod
    def _drop_empty_requests(cls, value: object) -> object:
        if isinstance(value, list):
            kept = []
            for item in value:
                if not (isinstance(item, str) and not item.strip()):
                    kept.append(item)
            return kept
        return value


class Hotel(BaseModel):
    """One hotel as returned by a provider. Everything shown to the user comes from here."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    city: str
    # None when the source has no neighbourhood data (LiteAPI); the area check may fill it in.
    area: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    # A real photo from the provider (https only). None when there is none: never a stand-in.
    photo_url: str | None = None
    price_per_night: Decimal
    currency: CurrencyCode
    # Guest rating out of 5. None means unrated (LiteAPI sends 0 for hotels with no score).
    rating: float | None = Field(default=None, ge=0, le=5)
    amenities: list[Amenity]
    # Soft traits such as quiet. None means not checked (LiteAPI until the stage 7 tagger),
    # which is different from an empty list (checked: none of them).
    tags: list[Preference] | None = Field(default_factory=list)
    description: str


class Reason(BaseModel):
    """Claude's one-sentence reason for one hotel. Only `reason` is ever shown as LLM text."""

    model_config = ConfigDict(extra="forbid")

    hotel_id: str
    reason: str


class Explanations(BaseModel):
    """The explain call's structured output: one Reason per top hotel."""

    model_config = ConfigDict(extra="forbid")

    reasons: list[Reason]
