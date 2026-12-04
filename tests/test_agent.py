import copy
import os
from datetime import date
from decimal import Decimal

import pytest
from anthropic.types import Message, StopReason, TextBlock, ToolUseBlock, Usage

from hotel_agent.agent import (
    ASK_TOOL,
    MAX_QUESTIONS,
    MODEL,
    NUDGE,
    SEARCH_HOTELS,
    SEARCH_HOTELS_SCHEMA,
    SEARCH_TOOL,
    UnderstandingFailed,
    build_system_prompt,
    tool_choice_for,
    understand_request,
    weekend_dates,
)
from hotel_agent.models import AMENITIES, PREFERENCES, SearchFilters, normalize_place_name

TODAY = date(2026, 12, 3)  # a Thursday

VALID_SEARCH = {
    "city": "Montreal",
    "area": "Old Montreal",
    "check_in": "2026-12-11",
    "check_out": "2026-12-13",
    "guests": 2,
    "max_price_per_night": 200,
    "currency": "CAD",
    "required_amenities": ["gym"],
    "preferences": ["quiet"],
}


# --- A fake Claude: replays scripted replies and records every request ---


class FakeClaude:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **request):
        # Copy, because the agent keeps appending to the same messages list.
        self.requests.append(copy.deepcopy(request))
        # An IndexError here means the agent made more calls than the test scripted.
        return self.replies.pop(0)


def tool_call(name, tool_input, call_id="toolu_1"):
    return Message(
        id="msg_1",
        type="message",
        role="assistant",
        model=MODEL,
        content=[ToolUseBlock(type="tool_use", id=call_id, name=name, input=tool_input)],
        stop_reason="tool_use",
        stop_sequence=None,
        usage=Usage(input_tokens=10, output_tokens=10),
    )


def text_reply(text, stop_reason: StopReason = "end_turn"):
    return Message(
        id="msg_1",
        type="message",
        role="assistant",
        model=MODEL,
        content=[TextBlock(type="text", text=text)],
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=Usage(input_tokens=10, output_tokens=10),
    )


def search(**overrides):
    tool_input = dict(VALID_SEARCH)
    tool_input.update(overrides)
    return tool_call(SEARCH_TOOL, tool_input)


def no_questions(question):
    raise AssertionError(f"The agent asked a question it should not have: {question}")


def run(fake, ask_user=no_questions, known_areas=None):
    return understand_request(
        "a quiet hotel in Old Montreal under $200 with a gym for next weekend",
        TODAY,
        fake.create,
        ask_user,
        known_areas,
    )


def last_tool_result(request):
    """The tool_result block the agent sent at the end of a request."""
    return request["messages"][-1]["content"][0]


# --- Happy path ---


def test_valid_search_returns_filters():
    fake = FakeClaude([search()])

    filters = run(fake)

    assert filters.city == "Montreal"
    assert filters.check_in == date(2026, 12, 11)
    assert filters.max_price_per_night == Decimal("200")
    assert filters.required_amenities == ["gym"]
    assert len(fake.requests) == 1


def test_request_uses_the_agreed_settings():
    fake = FakeClaude([search()])

    run(fake, known_areas=["Downtown", "Old Montreal"])

    request = fake.requests[0]
    tool_names = [tool["name"] for tool in request["tools"]]
    assert request["model"] == "claude-haiku-4-5"
    assert tool_names == [SEARCH_TOOL, ASK_TOOL]
    assert all(tool["strict"] for tool in request["tools"])
    assert request["tool_choice"] == {"type": "any", "disable_parallel_tool_use": True}
    assert "Thursday 2026-12-03" in request["system"]
    assert "Downtown, Old Montreal" in request["system"]


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5"])
def test_models_that_reject_forced_tool_use_get_auto(model):
    assert tool_choice_for(model) == {"type": "auto", "disable_parallel_tool_use": True}


def test_model_can_be_overridden_for_comparisons():
    fake = FakeClaude([search()])

    understand_request("a hotel", TODAY, fake.create, no_questions, model="claude-sonnet-5-5")

    assert fake.requests[0]["model"] == "claude-sonnet-5-5"
    assert fake.requests[0]["tool_choice"]["type"] == "auto"


def test_decimal_price_from_a_json_number_is_exact():
    fake = FakeClaude([search(max_price_per_night=199.99)])

    assert run(fake).max_price_per_night == Decimal("199.99")


# --- Validation and retries ---


def test_rule_error_goes_back_to_claude_then_succeeds():
    fake = FakeClaude([search(check_out="2026-12-10"), search()])

    filters = run(fake)

    error = last_tool_result(fake.requests[1])
    assert error["is_error"] is True
    assert "check_out" in error["content"]
    assert filters.check_out == date(2026, 12, 13)


def test_shape_error_goes_back_as_a_readable_message():
    fake = FakeClaude([search(required_amenities=["helipad"]), search()])

    run(fake)

    error = last_tool_result(fake.requests[1])
    assert error["is_error"] is True
    assert error["content"].startswith("required_amenities.0:")


def test_all_problems_are_sent_back_together():
    fake = FakeClaude([search(guests=0, check_out="2026-12-10"), search()])

    run(fake)

    lines = last_tool_result(fake.requests[1])["content"].splitlines()
    assert len(lines) == 2


def test_gives_up_after_the_retry_budget():
    # The first try plus 2 retries; a 4th call would raise IndexError in the fake.
    bad = search(check_out="2026-12-10")
    fake = FakeClaude([bad, bad, bad])

    with pytest.raises(UnderstandingFailed, match="still invalid"):
        run(fake)
    assert len(fake.requests) == 3


# --- Clarifying questions ---


def test_question_goes_to_the_user_and_the_answer_comes_back():
    asked = []

    def ask_user(question):
        asked.append(question)
        return "December 11 to 13"

    fake = FakeClaude([tool_call(ASK_TOOL, {"question": "Which dates?"}), search()])

    filters = run(fake, ask_user=ask_user)

    assert asked == ["Which dates?"]
    answer = last_tool_result(fake.requests[1])
    assert answer["content"] == "December 11 to 13"
    assert answer["is_error"] is False
    assert filters.check_in == date(2026, 12, 11)


def test_too_many_questions_fails():
    question = tool_call(ASK_TOOL, {"question": "Which city?"})
    fake = FakeClaude([question] * (MAX_QUESTIONS + 1))

    with pytest.raises(UnderstandingFailed, match="questions"):
        run(fake, ask_user=lambda question: "not sure")


# --- Replies without a tool call, and early stops ---


def test_text_reply_gets_a_nudge_then_succeeds():
    fake = FakeClaude([text_reply("Sure, let me look."), search()])

    run(fake)

    assert fake.requests[1]["messages"][-1] == {"role": "user", "content": NUDGE}


def test_repeated_text_replies_exhaust_the_budget():
    fake = FakeClaude([text_reply("Hmm.")] * 3)

    with pytest.raises(UnderstandingFailed, match="did not call a tool"):
        run(fake)


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_early_stop_raises(stop_reason):
    fake = FakeClaude([text_reply("", stop_reason=stop_reason)])

    with pytest.raises(UnderstandingFailed, match=stop_reason):
        run(fake)


# --- Prompt and schema ---


def test_weekend_dates_from_a_thursday():
    this_weekend, next_weekend = weekend_dates(TODAY)

    assert this_weekend == (date(2026, 12, 4), date(2026, 12, 6))
    assert next_weekend == (date(2026, 12, 11), date(2026, 12, 13))


def test_weekend_dates_on_a_friday_start_today():
    this_weekend, _ = weekend_dates(date(2026, 12, 4))

    assert this_weekend[0] == date(2026, 12, 4)


def test_system_prompt_states_the_weekends():
    prompt = build_system_prompt(TODAY)

    assert "check in 2026-12-11 and check out 2026-12-13" in prompt


def test_tool_schema_matches_search_filters():
    """If a field is added to SearchFilters but not to the tool (or the reverse), this fails."""
    properties = SEARCH_HOTELS_SCHEMA["properties"]

    assert SEARCH_HOTELS["input_schema"] is SEARCH_HOTELS_SCHEMA
    assert set(properties) == set(SearchFilters.model_fields)
    assert set(SEARCH_HOTELS_SCHEMA["required"]) == set(SearchFilters.model_fields)
    assert properties["required_amenities"]["items"]["enum"] == list(AMENITIES)
    assert properties["preferences"]["items"]["enum"] == list(PREFERENCES)


# --- Live: real Claude calls. Run with `uv run --env-file .env pytest -m live` ---

needs_key = pytest.mark.skipif(
    not os.environ.get("ANTHROPIC_API_KEY"), reason="ANTHROPIC_API_KEY is not set"
)


@pytest.mark.live
@needs_key
def test_live_readme_example():
    import anthropic

    client = anthropic.Anthropic()
    filters = understand_request(
        "a quiet hotel in Old Montreal under $200 with a gym for next weekend",
        TODAY,
        client.messages.create,
        no_questions,
        known_areas=["Downtown", "Griffintown", "Old Montreal", "Plateau Mont-Royal"],
    )

    assert normalize_place_name(filters.city) == "montreal"
    assert filters.area == "Old Montreal"
    assert (filters.check_in, filters.check_out) == (date(2026, 12, 11), date(2026, 12, 13))
    assert filters.max_price_per_night == Decimal("200")
    assert filters.currency == "CAD"
    assert filters.required_amenities == ["gym"]
    assert "quiet" in filters.preferences


@pytest.mark.live
@needs_key
def test_live_missing_dates_asks_a_question():
    import anthropic

    asked = []

    def ask_user(question):
        asked.append(question)
        return "December 11 to December 13"

    client = anthropic.Anthropic()
    filters = understand_request(
        "a quiet hotel in Montreal with a gym", TODAY, client.messages.create, ask_user
    )

    assert len(asked) >= 1
    assert (filters.check_in, filters.check_out) == (date(2026, 12, 11), date(2026, 12, 13))
