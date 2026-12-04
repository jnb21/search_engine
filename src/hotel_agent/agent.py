"""The agent loop: turn a plain-language request into validated SearchFilters.

Code fixes the order of steps. Claude makes one choice per reply: call search_hotels when the
city and dates are known, or ask_clarifying_question when they are not. Code validates every
search_hotels call and sends errors back for Claude to fix, at most MAX_VALIDATION_RETRIES times.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from anthropic.types import (
    Message,
    MessageParam,
    ToolChoiceParam,
    ToolParam,
    ToolResultBlockParam,
    ToolUseBlock,
)
from pydantic import ValidationError

from hotel_agent.models import AMENITIES, PREFERENCES, SearchFilters
from hotel_agent.validation import check_filters

MODEL = "claude-haiku-4-5"
MAX_TOKENS = 2048

# Each failed attempt (invalid filters or a reply with no tool call) uses one retry.
MAX_VALIDATION_RETRIES = 2
MAX_QUESTIONS = 3

SEARCH_TOOL = "search_hotels"
ASK_TOOL = "ask_clarifying_question"

# Strict tools: Claude's input is guaranteed to match the schema's shape. Optional values are
# "X or null" and still listed in `required`, as strict mode expects. Rules a schema cannot
# express (prices above 0, date order) are checked by check_filters.
SEARCH_HOTELS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "city": {"type": "string", "description": "City name, e.g. Montreal."},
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
    },
    "required": [
        "city",
        "area",
        "check_in",
        "check_out",
        "guests",
        "max_price_per_night",
        "currency",
        "required_amenities",
        "preferences",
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

ASK_CLARIFYING_QUESTION: ToolParam = {
    "name": ASK_TOOL,
    "description": "Ask the user one short question when the city or the dates are missing.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"question": {"type": "string"}},
        "required": ["question"],
        "additionalProperties": False,
    },
}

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


def build_system_prompt(today: date, known_areas: list[str] | None = None) -> str:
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
        "- If no currency is named, use the city's local currency. If no guest count is "
        "given, use 2.",
        f"- If {SEARCH_TOOL} returns an error, fix every problem it lists and call it again.",
    ]
    if known_areas:
        lines.append(
            "- If the user names a neighbourhood, set area to the matching name from this list, "
            "translating if needed: " + ", ".join(known_areas) + "."
        )
    return "\n".join(lines)


def understand_request(
    request: str,
    today: date,
    create_message: Callable[..., Message],
    ask_user: Callable[[str], str],
    known_areas: list[str] | None = None,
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
