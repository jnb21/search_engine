# Agentic Hotel Search

Describe the stay you want in plain language, and an AI agent finds a few hotels that fit and explains why each one fits.

> **Status:** design stage. This README records how the system will work; no code exists yet.

## Example

```
$ hotel-search "a quiet hotel in Old Montreal under $200 with a gym for next weekend"

Searching: Montreal (Old Montreal) · Dec 11–13 · ≤ $200/night · gym · prefers quiet

1. Hôtel Exemple — $179/night · ★ 4.6 · gym, wifi
   Tucked on a side street away from the Place Jacques-Cartier crowds, with an on-site gym.
2. ...
```

The example above is illustrative. Real output will come from the data layer.

## Design rule

**The LLM does what it is good at; plain code does everything that must be exact.**

| LLM (Claude) | Code |
|---|---|
| Understands the request and turns it into search filters | Validates the filters (dates, prices, amenity names) |
| Asks a follow-up when essential details are missing | Filters and ranks hotels deterministically |
| Writes a one-sentence reason for each pick | Checks that every hotel shown really came from the data |

## How a request flows

```
user text
   │
   ▼
1. Understand (LLM) ──► calls search_hotels tool with structured filters
   │                     (or asks a clarifying question if city/dates are missing)
   ▼
2. Validate (code) ───► Pydantic model; errors go back to the LLM to fix (capped retries)
   │
   ▼
3. Retrieve (code) ───► HotelProvider: fixture dataset or LiteAPI sandbox
   │
   ▼
4. Filter + rank (code) ► hard constraints, then a deterministic score
   │
   ▼
5. Explain (LLM) ─────► structured output: [{hotel_id, reason}] for the top picks
   │
   ▼
6. Ground (code) ─────► drop any hotel_id not in the results; render name/price/amenities from data
   │
   ▼
ranked picks with explanations
```

1. **Understand.** Claude receives the request and today's date, and calls a `search_hotels` tool whose strict
   JSON schema covers city, area, check-in/check-out, guests, max price per night, currency, required amenities
   and soft preferences (e.g. "quiet"). If the city or dates are missing, it asks the user instead of guessing.
2. **Validate.** The tool input is parsed into a Pydantic `SearchFilters` model. Dates must be valid ISO dates,
   check-in must not be in the past, check-out must come after check-in, prices must be positive, and amenities
   are normalized to a known vocabulary. Invalid input goes back to Claude as a tool error so it can correct itself.
3. **Retrieve.** A `HotelProvider` interface hides where hotel data comes from (see [Data layer](#data-layer)).
4. **Filter and rank.** Hard filters remove hotels that break a constraint, then a deterministic score orders the rest
   by rating, preference matches and distance. The same input always gives the same order.
5. **Explain.** Claude sees only the top-ranked hotel records and returns a short reason for each pick as structured output.
6. **Ground.** Code rejects any hotel id the LLM returns that is not in the retrieved results. Name, price and
   amenities are always rendered from the data, never from LLM text.

The agent loop is a hand-written loop over the Claude Messages API rather than an SDK helper, so each step
(validation errors, retries, grounding) is explicit and easy to follow.

## Data layer

| Provider | Source | Used for |
|---|---|---|
| `FixtureProvider` | Hand-built JSON dataset of ~30 Montreal hotels | Tests, evals, offline demos (deterministic) |
| `LiteAPIProvider` | [LiteAPI](https://www.liteapi.travel/) sandbox | Realistic data behind the same interface |

Swapping providers needs no change to the agent, because both implement the same interface.

## Evaluation

A small set of test queries (`evals/queries.jsonl`, ~15–20 cases) runs against the fixture provider. Each case
lists the expected filters and the expected or forbidden hotels, and some cases expect a clarifying question.

Metrics:

- **Filter extraction accuracy:** did the LLM produce the right structured filters?
- **Constraint satisfaction:** do all returned picks meet the hard constraints?
- **Grounding rate:** are all picks real hotels from the data? (target: 100%)
- **Clarification correctness:** does the agent ask when, and only when, details are missing?

Eval runs make real API calls, so the cost of a run is measured and reported.

## Planned layout

```
src/hotel_agent/
  cli.py            # command-line entry point
  agent.py          # agent loop: understand → validate → retrieve → rank → explain → ground
  models.py         # Pydantic models (SearchFilters, Hotel, Pick)
  validation.py     # date/price/amenity checks
  ranking.py        # deterministic filtering and scoring
  providers/
    base.py         # HotelProvider interface
    fixture.py      # local JSON dataset
    liteapi.py      # LiteAPI sandbox client
data/hotels.json    # fixture dataset
evals/
  queries.jsonl     # test queries with expected results
  run_eval.py       # eval runner and metrics
tests/              # unit tests
```

## Tech stack

- Python, managed with [uv](https://docs.astral.sh/uv/) and `pyproject.toml`
- [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python): Claude Haiku 4.5 (`claude-haiku-4-5`)
  for tool calling and structured output, chosen for low cost and latency so evals can run often
- Pydantic for validation, pytest for tests, ruff for linting

## Setup

Coming in stage 1. You will need:

- [uv](https://docs.astral.sh/uv/) installed
- A `.env` file (never committed) with `ANTHROPIC_API_KEY` and, for the LiteAPI provider, `LITEAPI_KEY`

## Roadmap

- [x] Design and README
- [ ] Stage 1: project skeleton, models, fixture dataset, provider interface, tests
- [ ] Stage 2: deterministic filtering and ranking, with unit tests
- [ ] Stage 3: agent loop (tool call → validate → retry → clarify)
- [ ] Stage 4: explanations, grounding check, CLI output
- [ ] Stage 5: eval set and runner, with a recorded baseline
- [ ] Stage 6: LiteAPI sandbox provider
- [ ] Stretch: HTTP API and a small web UI
