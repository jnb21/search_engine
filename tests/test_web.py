"""The web API, end to end over HTTP, with a fake Claude and the local data (no network)."""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from hotel_agent.providers.base import ProviderError
from hotel_agent.providers.fixture import FixtureProvider
from hotel_agent.web import MAX_TEXT, ProviderSetup, create_app
from tests.test_agent import (
    ASK_TOOL,
    README_REQUEST,
    README_TOP_IDS,
    FakeClaude,
    explain_reply,
    reasons_for,
    search,
    tool_call,
)

TODAY = date(2026, 12, 3)


def fixture_setup():
    fixture = FixtureProvider()
    return {"fixture": ProviderSetup(fixture, fixture.areas_by_city())}


def client_for(fake, providers=None, **kwargs):
    app = create_app(
        create_message=fake.create,
        providers=providers or fixture_setup(),
        today=lambda: TODAY,
        **kwargs,
    )
    return TestClient(app)


def events(response):
    assert response.status_code == 200, response.text
    lines = []
    for line in response.iter_lines():
        if line:
            lines.append(json.loads(line))
    return lines


def test_search_streams_progress_then_a_result_built_from_the_data():
    fake = FakeClaude([search(), explain_reply(reasons_for(README_TOP_IDS))])

    with client_for(fake) as client:
        got = events(
            client.post("/api/search", json={"request": README_REQUEST, "provider": "fixture"})
        )

    assert [e["type"] for e in got] == ["progress", "progress", "progress", "result"]
    assert [e["step"] for e in got[:3]] == ["understanding", "searching", "explaining"]
    result = got[-1]
    assert (
        result["summary"]
        == "Montreal (Old Montreal) · Dec 11–13 · ≤ 200 CAD/night · gym · prefers quiet"
    )
    first = result["hotels"][0]
    assert first["id"] == "mtl-001"
    assert first["name"] == "Maison du Port"  # from the data, not from Claude
    assert first["price_per_night"] == "179.00"
    assert first["reason"] == "Reason for mtl-001."
    assert result["no_results_message"] is None


def test_question_then_answer_continues_the_same_search():
    fake = FakeClaude(
        [
            tool_call(ASK_TOOL, {"missing": ["dates"], "question": "Which dates?"}),
            search(),
            explain_reply(reasons_for(README_TOP_IDS)),
        ]
    )

    with client_for(fake) as client:
        first = events(
            client.post("/api/search", json={"request": "a hotel", "provider": "fixture"})
        )
        question = first[-1]
        second = events(
            client.post(
                "/api/answer",
                json={"session_id": question["session_id"], "answer": "December 11 to 13"},
            )
        )

    assert question["type"] == "question" and question["question"] == "Which dates?"
    assert second[-1]["type"] == "result"
    assert len(second[-1]["hotels"]) == 5
    # The answer reached Claude as the tool result of its question.
    assert fake.requests[1]["messages"][-1]["content"][0]["content"] == "December 11 to 13"


def test_unknown_session_is_404():
    with client_for(FakeClaude([])) as client:
        response = client.post("/api/answer", json={"session_id": "nope", "answer": "hi"})

    assert response.status_code == 404


def test_unanswered_question_expires():
    fake = FakeClaude([tool_call(ASK_TOOL, {"missing": ["dates"], "question": "Which dates?"})])

    with client_for(fake, session_ttl_s=0.2) as client:
        question = events(
            client.post("/api/search", json={"request": "a hotel", "provider": "fixture"})
        )[-1]
        import time

        time.sleep(0.5)
        response = client.post(
            "/api/answer", json={"session_id": question["session_id"], "answer": "Dec 11"}
        )

    assert response.status_code == 404


@pytest.mark.parametrize("text", ["", "x" * (MAX_TEXT + 1)])
def test_empty_or_too_long_requests_are_rejected(text):
    with client_for(FakeClaude([])) as client:
        response = client.post("/api/search", json={"request": text, "provider": "fixture"})

    assert response.status_code == 422


def test_live_search_without_a_key_explains_what_to_do():
    with client_for(FakeClaude([])) as client:  # only the fixture is configured
        response = client.post("/api/search", json={"request": "a hotel", "provider": "liteapi"})

    assert response.status_code == 400
    assert "LITEAPI_KEY" in response.json()["detail"]


def test_provider_error_becomes_a_friendly_error_event():
    class BrokenProvider:
        def search(self, filters):
            raise ProviderError("LiteAPI did not respond in time.")

    fake = FakeClaude([search()])
    providers = {"fixture": ProviderSetup(BrokenProvider(), None)}

    with client_for(fake, providers=providers) as client:
        got = events(client.post("/api/search", json={"request": "a hotel", "provider": "fixture"}))

    assert got[-1] == {"type": "error", "message": "LiteAPI did not respond in time."}


def test_no_results_carries_the_hint():
    fake = FakeClaude([search(max_price_per_night=50)])

    with client_for(fake) as client:
        result = events(
            client.post("/api/search", json={"request": "cheap", "provider": "fixture"})
        )[-1]

    assert result["hotels"] == []
    assert "higher budget" in result["no_results_message"]


def test_config_lists_the_available_data_sources():
    with client_for(FakeClaude([])) as client:
        assert client.get("/api/config").json() == {"providers": ["fixture"]}


def test_too_many_open_searches_are_refused(monkeypatch):
    monkeypatch.setattr("hotel_agent.web.MAX_SESSIONS", 2)
    ask = tool_call(ASK_TOOL, {"missing": ["dates"], "question": "Which dates?"})
    fake = FakeClaude([ask, ask])  # two searches stay open, waiting for answers

    with client_for(fake) as client:
        for _ in range(2):
            events(client.post("/api/search", json={"request": "a hotel", "provider": "fixture"}))
        third = client.post("/api/search", json={"request": "a hotel", "provider": "fixture"})

    assert third.status_code == 429
