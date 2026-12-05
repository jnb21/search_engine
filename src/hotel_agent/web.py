"""Web front end: a small FastAPI app serving the page and streaming searches.

How a search with a clarifying question works over HTTP (a "paused search session"):

    POST /api/search  -> a background thread runs run_search(); its events go into a queue
                         and are streamed back as NDJSON (one JSON object per line):
                         progress ... then a question, a result or an error.
    (question)        -> the stream ends; the thread waits on the session's answer queue.
    POST /api/answer  -> the answer goes into that queue, the thread resumes, and the new
                         response streams the rest of the events.

State lives in this process's memory: fine for one server and a demo, not for scaling out.
Sessions expire after SESSION_TTL_S without an answer, so no thread waits forever.

Run: uv run --env-file .env hotel-search-web   (then open http://127.0.0.1:8000)
"""

import hashlib
import json
import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import anthropic
from anthropic.types import Message
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from hotel_agent.agent import SearchResult, run_search
from hotel_agent.formatting import (
    EXPECTED_ERRORS,
    NO_RESULTS_MESSAGE,
    describe_filters,
    friendly_error,
)
from hotel_agent.providers.base import HotelProvider
from hotel_agent.providers.fixture import FixtureProvider
from hotel_agent.providers.liteapi import LiteAPIProvider

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
MAX_TEXT = 500  # characters, for a request or an answer
MAX_SESSIONS = 10  # searches running or waiting at once: a cap on API spend
SESSION_TTL_S = 300  # how long a search waits for an answer
STREAM_WAIT_S = 120  # longest gap between two events before the stream gives up

NOT_BUILT_PAGE = (
    "<!doctype html><title>Agentic Hotel Search</title>"
    "<p>The web page is not built yet. Try the API at <a href='/docs'>/docs</a>.</p>"
)

ProviderName = Literal["liteapi", "fixture"]
log = logging.getLogger(__name__)


class SearchRequest(BaseModel):
    request: str = Field(min_length=1, max_length=MAX_TEXT)
    provider: ProviderName = "liteapi"


class AnswerRequest(BaseModel):
    session_id: str
    answer: str = Field(min_length=1, max_length=MAX_TEXT)


@dataclass
class ProviderSetup:
    provider: HotelProvider
    known_areas: dict[str, list[str]] | None


class SessionExpired(Exception):
    """Nobody answered the question in time."""


@dataclass
class Session:
    id: str
    events: queue.Queue = field(default_factory=queue.Queue)
    answers: queue.Queue = field(default_factory=queue.Queue)
    waiting_for_answer: bool = False
    finished: bool = False


def create_app(
    create_message: Callable[..., Message] | None = None,
    providers: dict[str, ProviderSetup] | None = None,
    today: Callable[[], date] = date.today,
    session_ttl_s: float = SESSION_TTL_S,
) -> FastAPI:
    """Build the app. Tests pass a fake `create_message` and the fixture provider."""
    if create_message is None:
        create_message = anthropic.Anthropic().messages.create
    if providers is None:
        providers = _real_providers()

    # /docs is FastAPI's interactive API page: handy locally, and the server is localhost-only.
    app = FastAPI(title="Agentic Hotel Search", docs_url="/docs", redoc_url=None)
    sessions: dict[str, Session] = {}
    lock = threading.Lock()

    def run_session(session: Session, search: SearchRequest, setup: ProviderSetup) -> None:
        def on_progress(step: str) -> None:
            session.events.put({"type": "progress", "step": step})

        def ask_user(question: str) -> str:
            session.waiting_for_answer = True
            session.events.put({"type": "question", "session_id": session.id, "question": question})
            try:
                return session.answers.get(timeout=session_ttl_s)
            except queue.Empty:
                raise SessionExpired from None
            finally:
                session.waiting_for_answer = False

        try:
            result = run_search(
                search.request,
                today(),
                create_message,
                ask_user,
                setup.provider,
                known_areas=setup.known_areas,
                on_progress=on_progress,
            )
            session.events.put({"type": "result", **serialize_result(result)})
        except SessionExpired:
            session.events.put({"type": "error", "message": "This search expired. Start again."})
        except EXPECTED_ERRORS as error:
            session.events.put({"type": "error", "message": friendly_error(error)})
        except Exception:
            log.exception("search failed")
            session.events.put({"type": "error", "message": friendly_error(Exception())})
        finally:
            session.finished = True
            with lock:
                sessions.pop(session.id, None)

    def stream(session: Session) -> Iterator[str]:
        """Forward events until one that ends this response: a question, a result or an error."""
        while True:
            try:
                event = session.events.get(timeout=STREAM_WAIT_S)
            except queue.Empty:
                event = {"type": "error", "message": "The search took too long. Try again."}
            yield json.dumps(event, ensure_ascii=False) + "\n"
            if event["type"] in ("question", "result", "error"):
                return

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        return {"providers": sorted(providers)}

    @app.post("/api/search")
    def start_search(search: SearchRequest) -> StreamingResponse:
        setup = providers.get(search.provider)
        if setup is None:
            raise HTTPException(400, _missing_provider_message(search.provider))
        with lock:
            if len(sessions) >= MAX_SESSIONS:
                raise HTTPException(429, "Too many searches at once. Try again in a minute.")
            session = Session(id=uuid.uuid4().hex)
            sessions[session.id] = session
        thread = threading.Thread(target=run_session, args=(session, search, setup), daemon=True)
        thread.start()
        return StreamingResponse(stream(session), media_type="application/x-ndjson")

    @app.post("/api/answer")
    def answer(reply: AnswerRequest) -> StreamingResponse:
        with lock:
            session = sessions.get(reply.session_id)
        if session is None or session.finished:
            raise HTTPException(404, "This search has ended. Start a new one.")
        if not session.waiting_for_answer:
            raise HTTPException(409, "This search is not waiting for an answer.")
        session.answers.put(reply.answer)
        return StreamingResponse(stream(session), media_type="application/x-ndjson")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        # Cache-busting: the CSS/JS links carry a hash of their content, so browsers
        # (Safari especially) never show a new page with an old stylesheet.
        page = WEB_DIR / "index.html"
        if not page.exists():
            return NOT_BUILT_PAGE
        return page.read_text().replace("{{v}}", _asset_version())

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app


def serialize_result(result: SearchResult) -> dict[str, Any]:
    """Everything the page shows, taken from the data. Only `reason` is Claude's text."""
    filters = result.filters
    hotels = []
    for item in result.items:
        hotel = item.ranked.hotel
        hotels.append(
            {
                "id": hotel.id,
                "name": hotel.name,
                "price_per_night": str(hotel.price_per_night),  # exact, as Decimal text
                "currency": hotel.currency,
                "rating": hotel.rating,
                "area": hotel.area,
                "distance_km": item.ranked.distance_km,
                "amenities": list(hotel.amenities),
                "photo_url": hotel.photo_url,
                "reason": item.reason,
                "reason_source": item.reason_source,
            }
        )
    return {
        "summary": describe_filters(filters),
        "requested_area": filters.area,
        "unsupported_requests": list(filters.unsupported_requests),
        "no_results_message": None if hotels else NO_RESULTS_MESSAGE,
        "hotels": hotels,
    }


def _real_providers() -> dict[str, ProviderSetup]:
    fixture = FixtureProvider()
    providers = {"fixture": ProviderSetup(fixture, fixture.areas_by_city())}
    liteapi_key = os.environ.get("LITEAPI_KEY")
    if liteapi_key:
        providers["liteapi"] = ProviderSetup(LiteAPIProvider(liteapi_key), None)
    return providers


def _missing_provider_message(name: str) -> str:
    if name == "liteapi":
        return "Live search needs LITEAPI_KEY in .env. Switch to Test data, or add the key."
    return f"Unknown data source: {name}"


def _asset_version() -> str:
    digest = hashlib.sha256()
    for name in ("app.css", "tokens.css", "app.js"):
        path = WEB_DIR / name
        if path.exists():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


def serve() -> None:
    """Entry point for `hotel-search-web`: local only, on http://127.0.0.1:8000."""
    import uvicorn

    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise SystemExit("No Anthropic API key found. Run: uv run --env-file .env hotel-search-web")
    started = time.strftime("%H:%M:%S")
    print(f"[{started}] Agentic Hotel Search on http://127.0.0.1:8000  (Ctrl+C to stop)")
    uvicorn.run(create_app(), host="127.0.0.1", port=8000, log_level="warning")
