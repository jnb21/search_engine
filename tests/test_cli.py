import json
from datetime import date
from decimal import Decimal

import anthropic
import httpx2
import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from hotel_agent.agent import ASK_TOOL, MODEL, SEARCH_TOOL
from hotel_agent.cli import (
    NO_KEY_MESSAGE,
    NO_LITEAPI_KEY_MESSAGE,
    NO_RESULTS_MESSAGE,
    main,
)
from hotel_agent.formatting import date_range
from hotel_agent.models import Hotel
from hotel_agent.providers.base import ProviderError, UnknownCityError

README_REQUEST = "a quiet hotel in Old Montreal under $200 with a gym for next weekend"
TOP_IDS = ["mtl-001", "mtl-003", "mtl-002", "mtl-008", "mtl-017"]

SEARCH_INPUT = {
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


def message(content, stop_reason):
    return Message(
        id="msg_1",
        type="message",
        role="assistant",
        model=MODEL,
        content=content,
        stop_reason=stop_reason,
        stop_sequence=None,
        usage=Usage(input_tokens=10, output_tokens=10),
    )


def tool_call(name, tool_input):
    block = ToolUseBlock(type="tool_use", id="toolu_1", name=name, input=tool_input)
    return message([block], "tool_use")


def explain_reply(ids):
    reasons = []
    for hotel_id in ids:
        reasons.append({"hotel_id": hotel_id, "reason": f"Reason for {hotel_id}."})
    return message([TextBlock(type="text", text=json.dumps({"reasons": reasons}))], "end_turn")


def scripted(*replies):
    """A fake client.messages.create that returns the replies in order."""
    remaining = list(replies)

    def create_message(**request):
        return remaining.pop(0)

    return create_message


def raising(error):
    def create_message(**request):
        raise error

    return create_message


def api_error(error_class, status_code):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status_code, request=request)
    return error_class("error", response=response, body=None)


# --- Output ---


def test_prints_the_filters_and_the_ranked_hotels(capsys):
    create = scripted(tool_call(SEARCH_TOOL, SEARCH_INPUT), explain_reply(TOP_IDS))

    exit_code = main(
        ["--provider", "fixture", README_REQUEST, "--today", "2026-12-03"], create_message=create
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert (
        "Searching: Montreal (Old Montreal) · Dec 11–13 · ≤ 200 CAD/night · gym · prefers quiet"
        in output
    )
    assert "1. Maison du Port — 179.00 CAD/night · ★ 4.6 · gym, wifi, breakfast" in output
    assert "   Reason for mtl-001." in output
    assert "5. Lofts du Canal — 199.00 CAD/night" in output


def test_no_matching_hotels_prints_a_hint(capsys):
    cheap = dict(SEARCH_INPUT, max_price_per_night=50)

    exit_code = main(
        ["--provider", "fixture", README_REQUEST, "--today", "2026-12-03"],
        create_message=scripted(tool_call(SEARCH_TOOL, cheap)),
    )

    assert exit_code == 0
    assert NO_RESULTS_MESSAGE in capsys.readouterr().out


def test_clarifying_question_is_shown_and_the_typed_answer_used(capsys, monkeypatch):
    typed = []

    def fake_input(prompt):
        typed.append(prompt)
        return "December 11 to 13"

    monkeypatch.setattr("builtins.input", fake_input)
    create = scripted(
        tool_call(ASK_TOOL, {"missing": ["dates"], "question": "Which dates?"}),
        tool_call(SEARCH_TOOL, SEARCH_INPUT),
        explain_reply(TOP_IDS),
    )

    exit_code = main(
        ["--provider", "fixture", "a quiet hotel in Montreal", "--today", "2026-12-03"],
        create_message=create,
    )

    assert exit_code == 0
    assert "Which dates?" in capsys.readouterr().out
    assert len(typed) == 1


def test_request_is_asked_for_when_not_given(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: README_REQUEST)
    create = scripted(tool_call(SEARCH_TOOL, SEARCH_INPUT), explain_reply(TOP_IDS))

    assert main(["--provider", "fixture", "--today", "2026-12-03"], create_message=create) == 0


@pytest.mark.parametrize(
    ("check_in", "check_out", "expected"),
    [
        (date(2026, 12, 11), date(2026, 12, 13), "Dec 11–13"),
        (date(2026, 12, 30), date(2027, 1, 2), "Dec 30–Jan 2"),
    ],
)
def test_date_range(check_in, check_out, expected):
    assert date_range(check_in, check_out) == expected


# --- Errors: one clear line on stderr and exit code 1 ---


def test_missing_api_key(capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    assert main(["--provider", "fixture", README_REQUEST]) == 1
    assert NO_KEY_MESSAGE in capsys.readouterr().err


def test_understanding_failure(capsys):
    text_only = message([TextBlock(type="text", text="Hmm.")], "end_turn")
    create = scripted(text_only, text_only, text_only)

    assert (
        main(
            ["--provider", "fixture", README_REQUEST, "--today", "2026-12-03"],
            create_message=create,
        )
        == 1
    )
    assert "could not turn that into a search" in capsys.readouterr().err


def test_unsupported_currency(capsys):
    in_dollars = dict(SEARCH_INPUT, currency="USD")

    exit_code = main(
        ["--provider", "fixture", README_REQUEST, "--today", "2026-12-03"],
        create_message=scripted(tool_call(SEARCH_TOOL, in_dollars)),
    )

    assert exit_code == 1
    assert "priced in CAD" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (api_error(anthropic.AuthenticationError, 401), "key was rejected"),
        (api_error(anthropic.RateLimitError, 429), "Rate limited"),
        (api_error(anthropic.InternalServerError, 500), "returned an error (500)"),
        (
            anthropic.APIConnectionError(
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            ),
            "Could not reach",
        ),
    ],
)
def test_api_errors_get_a_friendly_message(capsys, error, expected):
    exit_code = main(
        ["--provider", "fixture", README_REQUEST, "--today", "2026-12-03"],
        create_message=raising(error),
    )

    assert exit_code == 1
    assert expected in capsys.readouterr().err


# --- Stage 5: provider selection, distance, unsupported requests ---


class FakeProvider:
    """Returns one LiteAPI-like hotel: coordinates and an address, but no area name."""

    def __init__(self, error=None):
        self.error = error

    def search(self, filters):
        if self.error is not None:
            raise self.error
        return [
            Hotel(
                id="lp9667c",
                name="Hotel William Gray",
                city="Montréal",
                address="421 Rue Saint-Vincent",
                latitude=45.50729,
                longitude=-73.553391,
                price_per_night=Decimal("180.00"),
                currency="CAD",
                rating=None,
                amenities=["gym", "wifi"],
                description="Boutique hotel.",
            )
        ]


OLD_MONTREAL_SEARCH = dict(SEARCH_INPUT, area_latitude=45.507, area_longitude=-73.554)


def test_distance_from_the_area_is_shown_from_the_data(capsys):
    create = scripted(tool_call(SEARCH_TOOL, OLD_MONTREAL_SEARCH), explain_reply(["lp9667c"]))

    exit_code = main(
        [README_REQUEST, "--today", "2026-12-03"], create_message=create, provider=FakeProvider()
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert (
        "1. Hotel William Gray — 180.00 CAD/night · unrated · 0.1 km from Old Montreal · gym, wifi"
        in output
    )


def test_unsupported_requests_are_shown_as_a_note(capsys):
    with_charger = dict(SEARCH_INPUT, unsupported_requests=["EV charger"])
    create = scripted(tool_call(SEARCH_TOOL, with_charger), explain_reply(["lp9667c"]))

    main([README_REQUEST, "--today", "2026-12-03"], create_message=create, provider=FakeProvider())

    assert "Note: I can't filter on: EV charger." in capsys.readouterr().out


def test_liteapi_is_the_default_and_needs_its_key(capsys, monkeypatch):
    monkeypatch.delenv("LITEAPI_KEY", raising=False)

    exit_code = main([README_REQUEST], create_message=scripted())

    assert exit_code == 1
    assert NO_LITEAPI_KEY_MESSAGE in capsys.readouterr().err


@pytest.mark.parametrize(
    "error",
    [
        UnknownCityError("LiteAPI has no city named 'Atlantis' in CA."),
        ProviderError("LiteAPI down"),
    ],
)
def test_provider_errors_get_a_friendly_message(capsys, error):
    create = scripted(tool_call(SEARCH_TOOL, SEARCH_INPUT))

    exit_code = main(
        [README_REQUEST, "--today", "2026-12-03"],
        create_message=create,
        provider=FakeProvider(error=error),
    )

    assert exit_code == 1
    assert str(error) in capsys.readouterr().err
