import copy
import json
import os
from datetime import date
from decimal import Decimal

import pytest
from anthropic.types import Message, StopReason, TextBlock, ToolUseBlock, Usage

from hotel_agent.agent import (
    ASK_TOOL,
    CODE_FILLED_FIELDS,
    MAX_QUESTIONS,
    MODEL,
    NUDGE,
    SEARCH_HOTELS,
    SEARCH_HOTELS_SCHEMA,
    SEARCH_TOOL,
    UnderstandingFailed,
    build_system_prompt,
    drop_implausible_center,
    explain_hotels,
    fallback_reason,
    ground,
    run_search,
    tool_choice_for,
    understand_request,
    weekend_dates,
)
from hotel_agent.models import (
    AMENITIES,
    PREFERENCES,
    Explanations,
    Hotel,
    Reason,
    SearchFilters,
    normalize_place_name,
)
from hotel_agent.providers.fixture import FixtureProvider
from hotel_agent.ranking import rank_hotels

TODAY = date(2026, 12, 3)  # a Thursday

VALID_SEARCH = {
    "city": "Montreal",
    "country_code": "CA",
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

    run(fake, known_areas={"Montreal": ["Downtown", "Old Montreal"]})

    request = fake.requests[0]
    tool_names = [tool["name"] for tool in request["tools"]]
    assert request["model"] == "claude-haiku-4-5"
    assert tool_names == [SEARCH_TOOL, ASK_TOOL]
    assert all(tool["strict"] for tool in request["tools"])
    assert request["tool_choice"] == {"type": "any", "disable_parallel_tool_use": True}
    assert "Thursday 2026-12-03" in request["system"]
    assert "- Montreal: Downtown, Old Montreal" in request["system"]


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

    fake = FakeClaude(
        [tool_call(ASK_TOOL, {"missing": ["dates"], "question": "Which dates?"}), search()]
    )

    filters = run(fake, ask_user=ask_user)

    assert asked == ["Which dates?"]
    answer = last_tool_result(fake.requests[1])
    assert answer["content"] == "December 11 to 13"
    assert answer["is_error"] is False
    assert filters.check_in == date(2026, 12, 11)


def test_too_many_questions_fails():
    question = tool_call(ASK_TOOL, {"missing": ["city"], "question": "Which city?"})
    fake = FakeClaude([question] * (MAX_QUESTIONS + 1))

    with pytest.raises(UnderstandingFailed, match=f"more than {MAX_QUESTIONS} questions"):
        run(fake, ask_user=lambda question: "not sure")


def test_question_with_nothing_missing_is_sent_back_as_an_error():
    unneeded = tool_call(ASK_TOOL, {"missing": [], "question": "How many guests?"})
    fake = FakeClaude([unneeded, search()])

    filters = run(fake)  # no_questions: the user must never see this question

    error = last_tool_result(fake.requests[1])
    assert error["is_error"] is True
    assert "nothing to ask" in error["content"]
    assert filters.guests == 2


def test_repeated_unneeded_questions_exhaust_the_budget():
    unneeded = tool_call(ASK_TOOL, {"missing": [], "question": "How many guests?"})
    fake = FakeClaude([unneeded] * 3)

    with pytest.raises(UnderstandingFailed, match="did not need"):
        run(fake)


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
    claude_fields = set(SearchFilters.model_fields) - CODE_FILLED_FIELDS
    assert set(properties) == claude_fields
    assert set(SEARCH_HOTELS_SCHEMA["required"]) == claude_fields
    assert properties["required_amenities"]["items"]["enum"] == list(AMENITIES)
    assert properties["preferences"]["items"]["enum"] == list(PREFERENCES)


# --- Explain ---

README_REQUEST = "a quiet hotel in Old Montreal under $200 with a gym for next weekend"
README_TOP_IDS = ["mtl-001", "mtl-003", "mtl-002", "mtl-008", "mtl-017"]


def readme_filters():
    return SearchFilters.model_validate(VALID_SEARCH)


def readme_ranked():
    filters = readme_filters()
    return rank_hotels(FixtureProvider().search(filters), filters)


def explain_reply(pairs, stop_reason: StopReason = "end_turn"):
    """A structured-output reply: [(hotel_id, reason), ...] as Claude's JSON text."""
    reasons = []
    for hotel_id, reason in pairs:
        reasons.append({"hotel_id": hotel_id, "reason": reason})
    return text_reply(json.dumps({"reasons": reasons}), stop_reason=stop_reason)


def reasons_for(ids):
    pairs = []
    for hotel_id in ids:
        pairs.append((hotel_id, f"Reason for {hotel_id}."))
    return pairs


def test_explain_request_sends_only_the_top_hotels_and_a_schema():
    fake = FakeClaude([explain_reply(reasons_for(README_TOP_IDS))])

    explain_hotels(README_REQUEST, readme_filters(), readme_ranked(), fake.create)

    request = fake.requests[0]
    prompt = request["messages"][0]["content"]
    assert request["model"] == "claude-haiku-4-5"
    assert "tools" not in request
    assert request["output_config"]["format"]["type"] == "json_schema"
    for hotel_id in README_TOP_IDS:
        assert hotel_id in prompt
    assert "mtl-006" not in prompt  # 6th place: not shown, so not explained
    assert '"area_matched": false' in prompt  # mtl-008 is Downtown; Claude must be told
    assert '"missing_preferences": []' in prompt  # all five are quiet


def test_explain_prompt_lists_preferences_a_hotel_lacks():
    filters = SearchFilters.model_validate(
        dict(VALID_SEARCH, max_price_per_night=None, required_amenities=["parking"])
    )
    ranked = rank_hotels(FixtureProvider().search(filters), filters)
    fake = FakeClaude([explain_reply([])])

    explain_hotels("calm, with parking", filters, ranked, fake.create)

    assert (
        '"missing_preferences": [\n      "quiet"\n    ]'
        in fake.requests[0]["messages"][0]["content"]
    )


def test_explain_returns_validated_reasons():
    fake = FakeClaude([explain_reply([("mtl-001", "Quiet, with a gym.")])])

    explanations = explain_hotels(README_REQUEST, readme_filters(), readme_ranked(), fake.create)

    assert explanations == Explanations(
        reasons=[Reason(hotel_id="mtl-001", reason="Quiet, with a gym.")]
    )


@pytest.mark.parametrize(
    "reply",
    [
        text_reply("not json at all"),
        text_reply('{"reasons": [{"hotel_id": "mtl-001"}]}'),  # missing "reason"
        explain_reply(reasons_for(README_TOP_IDS), stop_reason="max_tokens"),
        text_reply("", stop_reason="refusal"),
    ],
)
def test_unusable_explanation_returns_none(reply):
    fake = FakeClaude([reply])

    assert explain_hotels(README_REQUEST, readme_filters(), readme_ranked(), fake.create) is None


# --- Ground ---


def result_ids(items):
    ids = []
    for item in items:
        ids.append(item.ranked.hotel.id)
    return ids


def test_ground_keeps_the_ranking_order_even_if_claude_reorders():
    reasons = []
    for hotel_id, text in reasons_for(list(reversed(README_TOP_IDS))):
        reasons.append(Reason(hotel_id=hotel_id, reason=text))

    items, dropped = ground(readme_ranked(), Explanations(reasons=reasons))

    assert result_ids(items) == README_TOP_IDS
    assert items[0].reason == "Reason for mtl-001."
    assert dropped == []


def test_ground_drops_hotels_that_are_not_in_the_results():
    explanations = Explanations(
        reasons=[
            Reason(hotel_id="mtl-999", reason="An invented hotel."),
            Reason(hotel_id="mtl-001", reason="Real."),
        ]
    )

    items, dropped = ground(readme_ranked(), explanations)

    assert dropped == ["mtl-999"]
    assert "mtl-999" not in result_ids(items)
    assert len(items) == 5


def test_ground_keeps_the_first_reason_for_a_repeated_hotel():
    explanations = Explanations(
        reasons=[
            Reason(hotel_id="mtl-001", reason="First."),
            Reason(hotel_id="mtl-001", reason="Second."),
        ]
    )

    items, _ = ground(readme_ranked(), explanations)

    assert items[0].reason == "First."


def test_ground_fills_missing_reasons_from_the_data():
    explanations = Explanations(reasons=[Reason(hotel_id="mtl-001", reason="Real.")])

    items, _ = ground(readme_ranked(), explanations)

    assert items[0].reason_source == "claude"
    assert items[1].reason_source == "fallback"
    assert items[1].reason == fallback_reason(items[1].ranked)


def test_ground_with_no_explanations_uses_fallbacks_for_all():
    items, dropped = ground(readme_ranked(), None)

    assert len(items) == 5
    assert all(item.reason_source == "fallback" for item in items)
    assert dropped == []


def test_fallback_reason_is_built_from_the_data():
    top = readme_ranked()[0]  # mtl-001: quiet, Old Montreal, 4.6

    assert fallback_reason(top) == "Matches: quiet; In Old Montreal; rated 4.6 out of 5."


# --- The whole search ---


def test_run_search_end_to_end_with_a_fake_claude():
    fake = FakeClaude([search(), explain_reply(reasons_for(README_TOP_IDS))])

    result = run_search(README_REQUEST, TODAY, fake.create, no_questions, FixtureProvider())

    assert result_ids(result.items) == README_TOP_IDS
    assert all(item.reason_source == "claude" for item in result.items)
    assert result.items[0].ranked.hotel.name == "Maison du Port"  # from the data
    assert result.dropped_ids == []
    assert len(fake.requests) == 2


def test_run_search_still_succeeds_when_the_explanation_fails():
    fake = FakeClaude([search(), text_reply("not json")])

    result = run_search(README_REQUEST, TODAY, fake.create, no_questions, FixtureProvider())

    assert result_ids(result.items) == README_TOP_IDS
    assert all(item.reason_source == "fallback" for item in result.items)


def test_no_matching_hotels_means_no_explain_call():
    fake = FakeClaude([search(max_price_per_night=50)])

    result = run_search(README_REQUEST, TODAY, fake.create, no_questions, FixtureProvider())

    assert result.items == []
    assert len(fake.requests) == 1  # only the understand call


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
        known_areas=FixtureProvider().areas_by_city(),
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


@pytest.mark.live
@needs_key
def test_live_full_search():
    import anthropic

    client = anthropic.Anthropic()
    provider = FixtureProvider()
    result = run_search(
        README_REQUEST,
        TODAY,
        client.messages.create,
        no_questions,
        provider,
        known_areas=provider.areas_by_city(),
    )

    assert result_ids(result.items) == README_TOP_IDS
    assert result.dropped_ids == []
    for item in result.items:
        assert item.reason_source == "claude"
        assert item.reason


# --- Stage 5: area center, unsupported requests ---


def test_unsupported_requests_flow_through():
    fake = FakeClaude([search(unsupported_requests=["EV charger"])])

    assert run(fake).unsupported_requests == ["EV charger"]


def test_explain_prompt_omits_area_matched_when_no_area_was_requested():
    filters = SearchFilters.model_validate(dict(VALID_SEARCH, area=None))
    ranked = rank_hotels(FixtureProvider().search(filters), filters)
    fake = FakeClaude([explain_reply([])])

    explain_hotels("a quiet hotel with a gym", filters, ranked, fake.create)

    assert "area_matched" not in fake.requests[0]["messages"][0]["content"]


def montreal_hotel(**overrides):
    data = {
        "id": "h1",
        "name": "Test",
        "city": "Montreal",
        "price_per_night": "150.00",
        "currency": "CAD",
        "rating": 4.0,
        "amenities": [],
        "description": "A test hotel.",
        "latitude": 45.50729,
        "longitude": -73.553391,
    }
    data.update(overrides)
    return Hotel.model_validate(data)


def test_plausible_center_is_kept():
    filters = readme_filters().model_copy(
        update={"area_latitude": 45.507, "area_longitude": -73.554}
    )

    kept = drop_implausible_center(filters, [montreal_hotel()])

    assert (kept.area_latitude, kept.area_longitude) == (45.507, -73.554)


def test_center_far_from_the_hotels_is_dropped():
    # Paris coordinates for a Montreal search: the area becomes unknown, not "far away".
    filters = readme_filters().model_copy(update={"area_latitude": 48.857, "area_longitude": 2.352})

    dropped = drop_implausible_center(filters, [montreal_hotel()])

    assert dropped.area_latitude is None and dropped.area_longitude is None
    assert dropped.area == "Old Montreal"


@pytest.mark.live
@needs_key
@pytest.mark.skipif(not os.environ.get("LITEAPI_KEY"), reason="LITEAPI_KEY is not set")
def test_live_liteapi_area_search():
    import anthropic

    from hotel_agent.providers.liteapi import LiteAPIProvider

    client = anthropic.Anthropic()
    result = run_search(
        "a quiet hotel in Old Montreal with a gym for next weekend",
        date.today(),
        client.messages.create,
        no_questions,
        LiteAPIProvider(os.environ["LITEAPI_KEY"]),
    )

    assert result.filters.area_latitude is not None  # Claude gave a center
    assert result.items, "expected real hotels"
    assert result.dropped_ids == []
    in_area = [item for item in result.items if item.ranked.area_matched]
    assert in_area, "expected at least one top hotel within 1 km of Old Montreal"
    for item in in_area:
        assert item.ranked.distance_km is not None and item.ranked.distance_km <= 1.0


class LocatingProvider:
    """A provider that can locate areas, like LiteAPI, and records the filters it searched with."""

    def __init__(self, center):
        self.center = center
        self.searched_with = None

    def locate_area(self, filters):
        return self.center

    def search(self, filters):
        self.searched_with = filters
        return [montreal_hotel(rating=4.5, amenities=["gym"])]  # the README request needs a gym


def test_run_search_fills_the_area_center_from_the_provider():
    provider = LocatingProvider(center=(45.5075, -73.5544))
    fake = FakeClaude([search(), explain_reply([("h1", "Close by.")])])

    result = run_search(README_REQUEST, TODAY, fake.create, no_questions, provider)

    assert provider.searched_with is not None
    assert (provider.searched_with.area_latitude, provider.searched_with.area_longitude) == (
        45.5075,
        -73.5544,
    )
    assert result.items[0].ranked.area_matched is True  # William Gray's coordinates, ~0.05 km


def test_run_search_without_a_locator_leaves_the_center_empty():
    fake = FakeClaude([search(), explain_reply(reasons_for(README_TOP_IDS))])

    result = run_search(README_REQUEST, TODAY, fake.create, no_questions, FixtureProvider())

    assert result.filters.area_latitude is None


def test_explain_prompt_marks_unchecked_preferences_and_near_matches():
    # A LiteAPI-like hotel: no tags yet, no area name, coordinates ~0.05 km from the center.
    filters = readme_filters().model_copy(
        update={"area_latitude": 45.507, "area_longitude": -73.554}
    )
    hotel = montreal_hotel(tags=None, amenities=["gym"])
    ranked = rank_hotels([hotel], filters)
    fake = FakeClaude([explain_reply([])])

    explain_hotels(README_REQUEST, filters, ranked, fake.create)

    prompt = fake.requests[0]["messages"][0]["content"]
    assert '"preferences_checked": false' in prompt
    assert "missing_preferences" not in prompt  # unknown, not missing
    assert '"area_match_basis": "distance from the area\'s center"' in prompt


def test_hotels_outside_the_radius_get_no_near_wording():
    filters = readme_filters().model_copy(
        update={"area_latitude": 45.507, "area_longitude": -73.554}
    )
    far_hotel = montreal_hotel(tags=None, amenities=["gym"], latitude=45.55, longitude=-73.65)
    ranked = rank_hotels([far_hotel], filters)
    fake = FakeClaude([explain_reply([])])

    explain_hotels(README_REQUEST, filters, ranked, fake.create)

    prompt = fake.requests[0]["messages"][0]["content"]
    assert '"area_matched": false' in prompt
    assert "area_match_basis" not in prompt


def test_run_search_reports_progress_in_order():
    steps = []
    fake = FakeClaude([search(), explain_reply(reasons_for(README_TOP_IDS))])

    run_search(
        README_REQUEST,
        TODAY,
        fake.create,
        no_questions,
        FixtureProvider(),
        on_progress=steps.append,
    )

    assert steps == ["understanding", "searching", "explaining"]


def test_no_results_skips_the_explaining_step():
    steps = []
    fake = FakeClaude([search(max_price_per_night=50)])

    run_search(
        README_REQUEST,
        TODAY,
        fake.create,
        no_questions,
        FixtureProvider(),
        on_progress=steps.append,
    )

    assert steps == ["understanding", "searching"]
