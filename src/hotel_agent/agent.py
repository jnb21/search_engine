"""The agent: understand the request, search, rank, explain, ground.

Code fixes the order of steps. Claude is called twice:
1. Understand: Claude makes one choice per reply, calling search_hotels when the city and dates
   are known or ask_clarifying_question when they are not. Code validates every search_hotels
   call and sends errors back for Claude to fix, at most MAX_VALIDATION_RETRIES times.
2. Explain: a separate call where Claude writes one sentence per top-ranked hotel.
Everything between and after (search, ranking, grounding) is plain code.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from anthropic.types import (
    Message,
    MessageParam,
    ToolChoiceParam,
    ToolParam,
    ToolResultBlockParam,
    ToolUseBlock,
)
from pydantic import ValidationError

from hotel_agent.geo import center_is_plausible
from hotel_agent.models import AMENITIES, PREFERENCES, Explanations, Hotel, SearchFilters
from hotel_agent.providers.base import AreaLocator, HotelProvider
from hotel_agent.ranking import RankedHotel, rank_hotels
from hotel_agent.validation import check_filters

MODEL = "claude-haiku-4-5"
MAX_TOKENS = 2048

# Each failed attempt (invalid filters or a reply with no tool call) uses one retry.
MAX_VALIDATION_RETRIES = 2
MAX_QUESTIONS = 3

SEARCH_TOOL = "search_hotels"
ASK_TOOL = "ask_clarifying_question"

# SearchFilters fields that code fills in, never Claude. Measured: Haiku gave Old Montreal the
# city's generic coordinates (1.2 km off), which made Downtown hotels look like Old Montreal.
# Exact coordinates come from the provider's place lookup instead (see run_search).
CODE_FILLED_FIELDS = {"area_latitude", "area_longitude"}

# Strict tools: Claude's input is guaranteed to match the schema's shape. Optional values are
# "X or null" and still listed in `required`, as strict mode expects. Rules a schema cannot
# express (prices above 0, date order) are checked by check_filters.
SEARCH_HOTELS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "city": {"type": "string", "description": "City name, e.g. Montreal."},
        "country_code": {
            "type": "string",
            "description": "ISO 3166-1 alpha-2 code of the city's country, e.g. CA for Montreal.",
        },
        "area": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "description": "Neighbourhood the user asked for, or null.",
        },
        "check_in": {"type": "string", "format": "date"},
        "check_out": {"type": "string", "format": "date"},
        "guests": {"type": "integer", "description": "Number of guests; 2 if not stated."},
        "max_price_per_night": {
            "anyOf": [{"type": "number"}, {"type": "null"}],
            "description": "Budget per night in `currency`, or null if none was given.",
        },
        "currency": {
            "type": "string",
            "description": "ISO 4217 code. If not stated, the city's local currency.",
        },
        "required_amenities": {
            "type": "array",
            "items": {"type": "string", "enum": list(AMENITIES)},
            "description": "Amenities the user requires. Empty if none.",
        },
        "preferences": {
            "type": "array",
            "items": {"type": "string", "enum": list(PREFERENCES)},
            "description": "Soft preferences such as quiet. Empty if none.",
        },
        "unsupported_requests": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Requirements with no matching amenity word, in the user's words.",
        },
    },
    "required": [
        "city",
        "country_code",
        "area",
        "check_in",
        "check_out",
        "guests",
        "max_price_per_night",
        "currency",
        "required_amenities",
        "preferences",
        "unsupported_requests",
    ],
    "additionalProperties": False,
}

SEARCH_HOTELS: ToolParam = {
    "name": SEARCH_TOOL,
    "description": (
        "Search for hotels. Call this only when the city and the check-in and check-out dates "
        "are known."
    ),
    "strict": True,
    "input_schema": SEARCH_HOTELS_SCHEMA,
}

# `missing` can only name the city or the dates, so a question about anything else (guests,
# budget) has nothing valid to point to. Measured on Haiku 4.5 before this field existed: 3 of 5
# fully specified README requests got an unnecessary "How many guests?".
ASK_CLARIFYING_QUESTION: ToolParam = {
    "name": ASK_TOOL,
    "description": "Ask the user one short question when the city or the dates are missing.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "missing": {
                "type": "array",
                "items": {"type": "string", "enum": ["city", "dates"]},
                "description": "What the request lacks: the city, the dates, or both.",
            },
            "question": {"type": "string"},
        },
        "required": ["missing", "question"],
        "additionalProperties": False,
    },
}

NOTHING_MISSING = (
    f"The city and the dates are known, so there is nothing to ask. Call {SEARCH_TOOL}, using the "
    "defaults for anything else."
)

TOOLS: list[ToolParam] = [SEARCH_HOTELS, ASK_CLARIFYING_QUESTION]

# These models return a 400 for tool_choice "any", so they get "auto" plus the nudge below.
MODELS_WITHOUT_FORCED_TOOL_USE = {
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-fable-5-1",
    "claude-mythos-5-1",
}


def tool_choice_for(model: str) -> ToolChoiceParam:
    """Force a tool call where the model allows it; always at most one call per reply.

    Measured on Haiku 4.5 with "auto": about 1 reply in 3 was plain text instead of a tool
    call, even with a prompt rule against it. "any" removes that at the source.
    """
    if model in MODELS_WITHOUT_FORCED_TOOL_USE:
        return {"type": "auto", "disable_parallel_tool_use": True}
    return {"type": "any", "disable_parallel_tool_use": True}


NUDGE = f"Please reply by calling {SEARCH_TOOL} or {ASK_TOOL}."


class UnderstandingFailed(Exception):
    """Claude could not produce valid filters within the retry and question budgets."""


def weekend_dates(today: date) -> tuple[tuple[date, date], tuple[date, date]]:
    """Return (this weekend, next weekend) as (Friday check-in, Sunday check-out) pairs.

    Code does this date math so Claude does not have to. "This weekend" is the coming Friday,
    or today if today is Friday. On a Saturday or Sunday it already points at the following
    Friday, a known simplification.
    """
    days_until_friday = (4 - today.weekday()) % 7
    this_friday = today + timedelta(days=days_until_friday)
    next_friday = this_friday + timedelta(days=7)
    this_weekend = (this_friday, this_friday + timedelta(days=2))
    next_weekend = (next_friday, next_friday + timedelta(days=2))
    return this_weekend, next_weekend


def build_system_prompt(today: date, known_areas: dict[str, list[str]] | None = None) -> str:
    this_weekend, next_weekend = weekend_dates(today)
    lines = [
        "You turn a hotel request into search filters for a hotel search engine.",
        "",
        f"Today is {today.strftime('%A')} {today.isoformat()}.",
        f'"This weekend" means check in {this_weekend[0]} and check out {this_weekend[1]}.',
        f'"Next weekend" means check in {next_weekend[0]} and check out {next_weekend[1]}.',
        "",
        "Rules:",
        f"- Every reply must be exactly one tool call. The user never sees your text, so a "
        f"question written as text is lost; ask it with {ASK_TOOL}.",
        f"- Call {SEARCH_TOOL} when the city and the stay dates are known.",
        f"- If the city or the dates are missing or unclear, call {ASK_TOOL} with one short "
        "question. Never guess them. Ask only about the city and the dates; everything else "
        "has a default or is optional.",
        "- Use only what the user asked for. Do not invent a budget, amenities or preferences.",
        "- Map the user's words onto the allowed words, e.g. 'fitness centre' -> gym, "
        "'calm' -> quiet.",
        "- Things the user requires ('with a gym', 'must have parking') go in required_amenities; "
        "things they would like go in preferences.",
        "- If the user requires something that matches no allowed amenity word (e.g. an EV "
        "charger), put it in unsupported_requests in their words, so they can be told.",
        "- If the user names a neighbourhood, set area to its common name.",
        "- If the user names only a well-known neighbourhood (e.g. Old Montreal, Shibuya), the "
        "city is the one it belongs to: set it and do not ask for the city.",
        "- If no currency is named, use the city's local currency. '$' or 'dollars' without a "
        "country also means the local currency (CAD in Montreal); use USD only when the user "
        "says US dollars or USD. If no guest count is given, use 2.",
        "- Dates without a year are the next occurrence on or after today; a range that passes "
        "December 31 ends in the next year. Do not ask which year.",
        "- Never ask to confirm something you can infer. Ask only when the city or the dates "
        "are genuinely missing.",
        f"- If {SEARCH_TOOL} returns an error, fix every problem it lists and call it again.",
    ]
    if known_areas:
        # Measured: with a flat list of area names, 3 of 5 requests naming only "Old Montreal"
        # got a question confirming the city. Stating each area's city removes that doubt.
        lines.append(
            "- If the user names a neighbourhood from the list below, set area to its name from "
            "the list (translating if needed, e.g. Vieux-Montréal -> Old Montreal) and set city "
            "to the city it is listed under. The city is then known: do not ask for it."
        )
        lines.append("")
        lines.append("Known neighbourhoods, by city:")
        for city, areas in known_areas.items():
            lines.append(f"- {city}: " + ", ".join(areas))
    return "\n".join(lines)


def understand_request(
    request: str,
    today: date,
    create_message: Callable[..., Message],
    ask_user: Callable[[str], str],
    known_areas: dict[str, list[str]] | None = None,
    model: str = MODEL,
) -> SearchFilters:
    """Run the loop until Claude produces valid filters, or raise UnderstandingFailed.

    `create_message` is `client.messages.create` in real use; tests pass a fake.
    `ask_user` shows Claude's question to the user and returns their answer.
    `model` defaults to Haiku 4.5; evals can pass another model to compare.
    """
    system = build_system_prompt(today, known_areas)
    tool_choice = tool_choice_for(model)
    messages: list[MessageParam] = [{"role": "user", "content": request}]
    failed_attempts = 0
    questions_asked = 0

    while True:
        response = create_message(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=TOOLS,
            tool_choice=tool_choice,
            messages=messages,
        )

        # Check why Claude stopped before reading what it said.
        if response.stop_reason in ("refusal", "max_tokens", "model_context_window_exceeded"):
            raise UnderstandingFailed(f"Claude stopped early: {response.stop_reason}.")

        if response.content:
            messages.append({"role": "assistant", "content": response.content})

        tool_call = _first_tool_call(response)

        if tool_call is None:
            failed_attempts += 1
            if failed_attempts > MAX_VALIDATION_RETRIES:
                raise UnderstandingFailed("Claude did not call a tool.")
            messages.append({"role": "user", "content": NUDGE})
            continue

        if tool_call.name == ASK_TOOL and not tool_call.input.get("missing"):
            # A question that names nothing missing is unnecessary; send it back as an error.
            failed_attempts += 1
            if failed_attempts > MAX_VALIDATION_RETRIES:
                raise UnderstandingFailed("Claude kept asking questions it did not need.")
            messages.append(
                {"role": "user", "content": [_tool_result(tool_call, NOTHING_MISSING, True)]}
            )
            continue

        if tool_call.name == ASK_TOOL:
            questions_asked += 1
            if questions_asked > MAX_QUESTIONS:
                raise UnderstandingFailed(f"Claude asked more than {MAX_QUESTIONS} questions.")
            question = str(tool_call.input.get("question", ""))
            answer = ask_user(question)
            messages.append({"role": "user", "content": [_tool_result(tool_call, answer)]})
            continue

        if tool_call.name == SEARCH_TOOL:
            filters, errors = _validate(tool_call.input, today)
            if filters is not None:
                return filters
        else:
            errors = [f"Unknown tool {tool_call.name!r}."]

        failed_attempts += 1
        if failed_attempts > MAX_VALIDATION_RETRIES:
            raise UnderstandingFailed("Filters still invalid after retries: " + " ".join(errors))
        error_text = "\n".join(errors)
        messages.append(
            {"role": "user", "content": [_tool_result(tool_call, error_text, is_error=True)]}
        )


def _first_tool_call(response: Message) -> ToolUseBlock | None:
    for block in response.content:
        if block.type == "tool_use":
            return block
    return None


def _tool_result(
    tool_call: ToolUseBlock, text: str, is_error: bool = False
) -> ToolResultBlockParam:
    return {
        "type": "tool_result",
        "tool_use_id": tool_call.id,
        "content": text,
        "is_error": is_error,
    }


def _validate(tool_input: object, today: date) -> tuple[SearchFilters | None, list[str]]:
    """Shape check (Pydantic), then rule check (check_filters). Returns filters or all errors."""
    try:
        filters = SearchFilters.model_validate(tool_input)
    except ValidationError as error:
        messages = []
        for problem in error.errors():
            location = ".".join(str(part) for part in problem["loc"])
            messages.append(f"{location}: {problem['msg']}")
        return None, messages

    errors = check_filters(filters, today)
    if errors:
        return None, errors
    return filters, []


# --- Step 5: explain ---

EXPLAIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reasons": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"hotel_id": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["hotel_id", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["reasons"],
    "additionalProperties": False,
}

EXPLAIN_SYSTEM = (
    "You explain hotel search results. For each hotel you are given, write one short sentence "
    "(under 30 words) on why it fits the user's request.\n"
    "Rules:\n"
    "- Use only facts in that hotel's record. Do not invent amenities, views, distances or "
    "prices.\n"
    "- Describe the hotel with what its record says, without upgrading it: 'keeps rooms "
    "silent' is not 'soundproof', 'wifi' is not 'free internet'. Do not reuse the user's "
    "words for a feature unless the record supports them.\n"
    "- Never say free, included or complimentary unless the record says so.\n"
    "- Do not mention the price, the rating or any number, even when the user gave a total "
    "budget: they are printed next to your sentence from the data. Say what makes the hotel "
    "fit instead.\n"
    "- Be honest: if area_matched is false, say the hotel is outside the area.\n"
    "- If area_match_basis is given, the hotel is near the area: say near, not in.\n"
    "- If preferences_checked is false, the hotel was not checked for traits such as quiet: "
    "do not say it has or lacks them.\n"
    "- missing_preferences lists what the user wanted that this hotel does not have. Never "
    "describe the hotel with a missing preference or a synonym of it (for quiet: calm, "
    "peaceful, tranquil). You may say plainly that it lacks it.\n"
    "- Return exactly one reason per hotel, using its hotel_id."
)


def build_explain_prompt(request: str, filters: SearchFilters, ranked: list[RankedHotel]) -> str:
    """The user message for the explain call: the request, the filters and the top hotels only."""
    hotels = []
    for item in ranked:
        hotel = item.hotel
        # Code states what is missing, so Claude does not have to infer it. Measured before
        # this field: 4 of 20 reasons for non-quiet hotels still called them calm or peaceful.
        missing_preferences = []
        for preference in filters.preferences:
            if preference not in item.matched_preferences and preference not in missing_preferences:
                missing_preferences.append(preference)
        record = {
            "hotel_id": hotel.id,
            "name": hotel.name,
            "area": hotel.area,
            "address": hotel.address,
            "price_per_night": f"{hotel.price_per_night} {hotel.currency}",
            "rating": hotel.rating,
            "amenities": hotel.amenities,
            "tags": hotel.tags,
            "description": hotel.description,
            "matched_preferences": item.matched_preferences,
        }
        if hotel.tags is None:
            # Not checked is not the same as missing: never say it lacks them.
            record["preferences_checked"] = False
        else:
            record["missing_preferences"] = missing_preferences
        # Only state the area match when an area was requested and we could tell. Sending
        # "false" when no area was asked for would invite "in a different area" claims.
        if item.area_matched is not None:
            record["area_matched"] = item.area_matched
            if item.area_matched and hotel.area is None and item.distance_km is not None:
                # Matched by distance, not by name: within 1 km of the center is "near".
                record["area_match_basis"] = "distance from the area's center"
        hotels.append(record)
    return (
        f"User request: {request}\n\n"
        f"Search filters: {filters.model_dump_json()}\n\n"
        f"Hotels, best first:\n{json.dumps(hotels, indent=2, ensure_ascii=False)}"
    )


def explain_hotels(
    request: str,
    filters: SearchFilters,
    ranked: list[RankedHotel],
    create_message: Callable[..., Message],
    model: str = MODEL,
) -> Explanations | None:
    """One structured-output call. Returns None if Claude's answer cannot be used.

    None is not an error for the search: grounding then fills in reasons written by code.
    """
    response = create_message(
        model=model,
        max_tokens=MAX_TOKENS,
        system=EXPLAIN_SYSTEM,
        messages=[{"role": "user", "content": build_explain_prompt(request, filters, ranked)}],
        output_config={"format": {"type": "json_schema", "schema": EXPLAIN_SCHEMA}},
    )
    if response.stop_reason != "end_turn":
        return None

    for block in response.content:
        if block.type == "text":
            try:
                return Explanations.model_validate_json(block.text)
            except ValidationError:
                return None
    return None


# --- Step 6: ground ---

ReasonSource = Literal["claude", "fallback"]


@dataclass(frozen=True)
class SearchResultItem:
    """One hotel to show. Name, price and amenities come from `ranked.hotel`, never from Claude."""

    ranked: RankedHotel
    reason: str
    reason_source: ReasonSource


@dataclass(frozen=True)
class SearchResult:
    filters: SearchFilters
    items: list[SearchResultItem]
    # Hotel ids Claude returned that were not in the results. Should be empty; evals count it.
    dropped_ids: list[str]


def fallback_reason(item: RankedHotel) -> str:
    """A reason written by code from the data, used when Claude's reason is missing."""
    hotel = item.hotel
    parts = []
    if item.matched_preferences:
        parts.append("Matches: " + ", ".join(item.matched_preferences))
    if hotel.area is not None:
        parts.append(f"In {hotel.area}")
    if hotel.rating is not None:
        parts.append(f"rated {hotel.rating} out of 5")
    else:
        parts.append("not yet rated")
    return "; ".join(parts) + "."


def ground(
    ranked: list[RankedHotel], explanations: Explanations | None
) -> tuple[list[SearchResultItem], list[str]]:
    """Attach reasons to the ranked hotels. Keeps the ranking's order; drops unknown ids."""
    ranked_ids = set()
    for item in ranked:
        ranked_ids.add(item.hotel.id)

    reasons_by_id: dict[str, str] = {}
    dropped_ids = []
    if explanations is not None:
        for reason in explanations.reasons:
            if reason.hotel_id not in ranked_ids:
                dropped_ids.append(reason.hotel_id)
            elif reason.hotel_id not in reasons_by_id:
                # First reason wins if Claude repeats a hotel.
                reasons_by_id[reason.hotel_id] = reason.reason

    items = []
    for item in ranked:
        text = reasons_by_id.get(item.hotel.id, "").strip()
        if text:
            items.append(SearchResultItem(item, text, "claude"))
        else:
            items.append(SearchResultItem(item, fallback_reason(item), "fallback"))
    return items, dropped_ids


# --- The whole search ---


def locate_area(filters: SearchFilters, provider: HotelProvider) -> SearchFilters:
    """Fill in the area's exact center when an area was named and the provider can find it."""
    if filters.area is None or not isinstance(provider, AreaLocator):
        return filters
    center = provider.locate_area(filters)
    if center is None:
        return filters
    return filters.model_copy(update={"area_latitude": center[0], "area_longitude": center[1]})


def drop_implausible_center(filters: SearchFilters, hotels: list[Hotel]) -> SearchFilters:
    """Forget Claude's area center if it is far from the hotels (the area becomes unknown).

    The provider makes the same check before fetching around the center; this one stops
    ranking from measuring distances from a wrong point.
    """
    latitude, longitude = filters.area_latitude, filters.area_longitude
    if latitude is None or longitude is None:
        return filters

    positions = []
    for hotel in hotels:
        if hotel.latitude is not None and hotel.longitude is not None:
            positions.append((hotel.latitude, hotel.longitude))
    if center_is_plausible(latitude, longitude, positions):
        return filters
    return filters.model_copy(update={"area_latitude": None, "area_longitude": None})


def run_search(
    request: str,
    today: date,
    create_message: Callable[..., Message],
    ask_user: Callable[[str], str],
    provider: HotelProvider,
    known_areas: dict[str, list[str]] | None = None,
    model: str = MODEL,
    on_progress: Callable[[str], None] | None = None,
) -> SearchResult:
    """Understand → search → rank → explain → ground. Code decides the order.

    `on_progress` is told each step as it starts ("understanding", "searching", "explaining"),
    so a UI can show real progress instead of a timer.
    """

    def progress(step: str) -> None:
        if on_progress is not None:
            on_progress(step)

    progress("understanding")
    filters = understand_request(request, today, create_message, ask_user, known_areas, model)
    progress("searching")
    filters = locate_area(filters, provider)
    hotels = provider.search(filters)
    filters = drop_implausible_center(filters, hotels)
    ranked = rank_hotels(hotels, filters)

    if not ranked:
        # Nothing to explain, so no second Claude call.
        return SearchResult(filters=filters, items=[], dropped_ids=[])

    progress("explaining")
    explanations = explain_hotels(request, filters, ranked, create_message, model)
    items, dropped_ids = ground(ranked, explanations)
    return SearchResult(filters=filters, items=items, dropped_ids=dropped_ids)
