# Agentic Hotel Search

Describe the stay you want in plain language, and an AI agent finds a few hotels that fit and explains why each one fits.

The project only finds hotels. It does not book: once you like a hotel, you book it wherever you choose.

> **Status:** stages 1–6 of 7 done. `hotel-search` searches real hotels in any city LiteAPI covers
> (live prices and availability), or the local Montreal test data with `--provider fixture`.

## Example

Real output on live LiteAPI sandbox data (`--today` fixes the date so the demo is reproducible):

```
$ hotel-search --today 2026-12-03 'a hotel in Shibuya with breakfast for next weekend'

Searching: Tokyo (Shibuya) · Dec 11–13 · breakfast

1. Cerulean Tower Tokyu Hotel, A Pan Pacific Partner Hotel — 90877.50 JPY/night · ★ 4.5 · 0.7 km from Shibuya · gym, spa, wifi, parking, breakfast, restaurant, bar, accessible, air_conditioning
   Located in central Shibuya with breakfast included and multiple on-site dining options.
2. Hotel Indigo Tokyo Shibuya by IHG — 103469.50 JPY/night · ★ 4.5 · 0.6 km from Shibuya · gym, wifi, parking, breakfast, restaurant, bar, accessible, air_conditioning
   Situated in Shibuya near Shibuya Scramble Crossing with daily breakfast service.
...
4. Hotel Ryumeikan Ochanomizu Honten — 95245.00 JPY/night · ★ 4.9 · 6.8 km from Shibuya · wifi, parking, breakfast
   Offers breakfast, but located outside the Shibuya area.
```

On the local Montreal test data (`--provider fixture`), where hotels carry hand-written traits such as quiet:

```
$ hotel-search --provider fixture --today 2026-12-03 'a quiet hotel in Old Montreal under $200 with a gym for next weekend'

Searching: Montreal (Old Montreal) · Dec 11–13 · ≤ 200 CAD/night · gym · prefers quiet

1. Maison du Port — 179.00 CAD/night · ★ 4.6 · gym, wifi, breakfast
   Stone-walled rooms on a quiet side street in Old Montreal with gym and fitness facilities.
2. Auberge des Remparts — 165.00 CAD/night · ★ 4.4 · gym, wifi
   Restored historic building in Old Montreal offering quiet surroundings and basement gym.
3. Hotel Cour Saint-Paul — 200.00 CAD/night · ★ 4.4 · gym, wifi, bar
   Old Montreal hotel with inner courtyard design providing quiet rooms and on-site gym.
4. Tour Peel Suites — 175.00 CAD/night · ★ 4.5 · gym, wifi, kitchen
   Soundproofed suites with 24-hour gym, though located in Downtown rather than Old Montreal.
5. Lofts du Canal — 199.00 CAD/night · ★ 4.5 · gym, kitchen, wifi, air_conditioning
   Quiet canal-facing lofts with gym, but situated in Griffintown outside Old Montreal.
```

The first line of each hotel (name, price, rating, amenities) is printed from the data; only the
sentence under it is written by Claude. If the city or dates are missing, it asks first:

```
$ hotel-search 'somewhere calm in vieux-montréal with parking'

When would you like to check in and check out?
> December 11 to 13
```

## Design rule

**The LLM does what it is good at; plain code does everything that must be exact.**

| LLM (Claude) | Code |
|---|---|
| Understands the request and turns it into search filters | Validates the filters (dates, prices, amenity names) |
| Asks a follow-up when essential details are missing | Filters and ranks hotels deterministically |
| Writes a one-sentence reason for each hotel shown | Checks that every hotel shown really came from the data |

## How a request flows

```
user text
   │
   ▼
1. Understand (LLM) ──► calls search_hotels tool with structured filters
   │                     (or ask_clarifying_question if city/dates are missing)
   ▼
2. Validate (code) ───► Pydantic model; errors go back to the LLM to fix (at most 2 retries)
   │
   ▼
3. Retrieve (code) ───► HotelProvider: LiteAPI for real searches, a local file for tests and evals
   │
   ▼
4. Filter + rank (code) ► hard constraints, then a deterministic score
   │
   ▼
5. Explain (LLM) ─────► structured output: [{hotel_id, reason}] for the top hotels
   │
   ▼
6. Ground (code) ─────► drop any hotel_id not in the results; render name/price/amenities from data
   │
   ▼
ranked hotels with explanations
```

1. **Understand.** Claude receives the request and today's date, and two tools with strict JSON schemas (see
   [Claude calls and tools](#claude-calls-and-tools)). `search_hotels` covers city, area, check-in/check-out, guests,
   max price per night, currency, required amenities and soft preferences (e.g. "quiet"). Amenities and preferences
   come from fixed word lists, so Claude can only pick words the ranker can match. With no currency named, Claude uses
   the city's local currency; with no guest count, 2. If the city or dates are missing, Claude calls
   `ask_clarifying_question` instead of guessing.
2. **Validate.** The tool input is parsed into a Pydantic `SearchFilters` model. The strict schema fixes the shape;
   code checks what a schema cannot: prices and guest counts above zero, check-out after check-in, and check-in not
   before today. Today's date is passed in, the same date Claude was given. Invalid input goes back to Claude as a
   tool error so it can correct itself, at most twice.
3. **Retrieve.** A `HotelProvider` interface hides where hotel data comes from (see [Data layer](#data-layer)).
   Every provider returns hotels in the requested city, priced in the requested currency. When the user names an
   area, the provider first finds its **exact center** with LiteAPI's place lookup (Google Places, $0.01) and also
   fetches the hotels within 1 km of it, so hotels in the area are considered even beyond the city's first 1,000.
   Claude only names the area: asked for coordinates, it gave Old Montreal the city's generic center, 1.2 km off.
4. **Filter and rank.** Hard filters remove hotels over the budget or missing a required amenity. A score orders the
   rest: the rating (0–5), plus 1 per matched preference, plus 1 if the area matches. Ties go to the cheaper hotel,
   then the hotel id, so the same input always gives the same order. The top 5 move on. The area matches by name
   when the hotel has one (local file), otherwise by distance: within 1 km of the area's center (LiteAPI). Names
   match regardless of case, accents and hyphens ("Vieux-Montréal" = "vieux montreal"). Unrated hotels start at 0
   and earn points like any other. The weights will be tuned with the evals.
5. **Explain.** In a second, separate call, Claude sees only the top-ranked hotel records and returns a short reason
   for each as structured output. Claude never receives search results as a tool result.
6. **Ground.** Code drops any hotel id the LLM returns that is not in the retrieved results, and keeps the ranked
   order. Name, price and amenities are always rendered from the data, never from LLM text.

The agent loop is a hand-written loop over the Claude Messages API rather than an SDK helper, so each step
(validation errors, retries, grounding) is explicit and easy to follow.

## Claude calls and tools

Claude can call two tools, both in step 1. It calls exactly one per reply: the request sets `tool_choice` to
`any` (a tool call is required) with parallel calls disabled. Models that reject `any` (Opus 5.5, Sonnet 5.5)
get `auto`, and code nudges Claude back if it replies with text. Measured on Haiku 4.5 with `auto`, about one
reply in three was plain text even with a prompt rule against it; with `any`, none were.

| Tool | Claude calls it when | What code does with it |
|---|---|---|
| `search_hotels` | The city and dates are known | Validates the filters. If they are valid, code runs steps 3–6; if not, the error goes back to Claude |
| `ask_clarifying_question` | The city or dates are missing | Shows the question to the user |

The other Claude calls use structured output and no tools:

| Call | When | Returns |
|---|---|---|
| Explain | Step 5 of each search | `{hotel_id, reason}` for each top hotel |
| Eval judge | During eval runs | Whether each reason is supported by the hotel's data |
| Attribute tagger | Offline, when hotel data changes | Tags such as "quiet" for each hotel |

Every other step is a plain function that code calls. A search makes at most two Claude calls, plus retries.

## Agent components

The system has one agent. Claude makes choices only in step 1. Plain code runs every other step in a fixed order.

| Component | In this project |
|---|---|
| Perception | Claude reads the request and today's date, then the tool results and validation errors |
| Orchestrator | `agent.py`: code fixes the step order and caps retries; Claude does not plan the steps |
| Communication | Typed contracts: the two tool schemas, tool results (validation failures go back as errors), and the Pydantic models passed between steps |
| Action | Read-only: search hotels, ask a clarifying question, show the results. Nothing is booked or changed |
| Verification | Pydantic validation, hard filters and the grounding check |
| Learning | Within a request, Claude fixes its filters after validation errors. Across versions, learning is the eval loop: a failure found in evals or real use becomes a new eval case, then the prompt, schema or ranking is changed and measured against the baseline. Nothing is remembered between users |

### Roles ranked by utility

Each row is a role the system could fill, ranked by how much it adds to correct, trustworthy results for its
cost and risk. Most roles are plain code or a single LLM call, not a separate agent.

| Rank | Role | What it does | Built as | Plan |
|---|---|---|---|---|
| 1 | Request understanding | Turns the user's text into `SearchFilters` | LLM, step 1 | Stage 3 |
| 2 | Validator | Rejects bad dates, prices and amenity names | Code | Stages 1, 3 |
| 3 | Ranker | Applies hard filters, then a deterministic score | Code | Stage 2 |
| 4 | Grounding check | Drops any hotel id that is not in the results | Code | Stage 4 |
| 5 | Clarifier | Asks a question when the city or dates are missing | LLM, same call as rank 1 | Stage 3 |
| 6 | Explainer | Writes a one-sentence reason for each top hotel | LLM, one structured-output call | Stage 4 |
| 7 | Eval judge | Grades whether each reason is supported by the hotel's data | LLM, during evals only | Stage 6 |
| 8 | Attribute tagger | Tags hotels with soft traits such as "quiet" from their descriptions, ahead of time, so ranking stays deterministic | LLM, offline | Stage 7 |
| 9 | Refinement | Handles follow-ups such as "cheaper" or "closer to the metro" by adjusting the last search | LLM, multi-turn | Stretch |
| 10 | Review summarizer | Summarizes guest reviews for each top hotel | LLM | Later, if the provider returns reviews |
| 11 | LLM planner | Lets Claude choose the order of steps | — | Not planned: swaps exact code for guesses, and with only search and clarify there is nothing to route |
| 12 | Preference memory | Remembers a user's tastes across searches | — | Out of scope: the project only finds hotels |
| 13 | Booking | Books a room | — | Out of scope: you book wherever you choose |
| 14 | Price watcher | Re-checks prices on a schedule and sends alerts | — | Out of scope: the project only finds hotels |

## Data layer

Hotel data comes from [LiteAPI](https://www.liteapi.travel/). A local file stays alongside it for tests and evals.

| Provider | Source | Used for | From |
|---|---|---|---|
| `LiteAPIProvider` | LiteAPI sandbox: any city it covers, live prices and availability | Real searches (default) | Stage 5 |
| `FixtureProvider` | Hand-built JSON dataset of ~30 Montreal hotels | Tests, evals, offline demos | Stage 1 |

Both implement the same `HotelProvider` interface, so the agent does not change when the provider does.

The local file is kept for two reasons:

- **Evals need data that does not change.** Live prices and availability move every day, so on live data a lower
  score could mean a hotel sold out rather than a worse agent. On fixed data, a score change comes from your change.
- **Stages 1–4 and the tests need no LiteAPI key or network**, and spend no API calls.

`liteapi.py` translates LiteAPI's data into the `Hotel` model. Facts checked against real sandbox responses:

- **City names must match LiteAPI's spelling exactly** ("Montréal"), so the city is matched accent-insensitively
  against LiteAPI's own city list first.
- **Prices are totals for the stay**, so they are divided by the number of nights. Hotels with no rate for the
  dates are unavailable and left out.
- **Ratings are out of 10**, halved to 0–5; **0 means no score** (seen on hotels with hundreds of reviews), shown as
  "unrated".
- **Amenities** come from a hand-reviewed table of LiteAPI facility ids (113 of 820), reviewed against the full list:
  keyword matching would turn "No parking available" into parking and "Upper floors accessible by stairs only"
  into accessible.
- **Soft traits** such as "quiet" are not LiteAPI fields. Until the stage 7 tagger, LiteAPI hotels are marked
  "not checked" for them, and explanations say so instead of claiming the hotel has or lacks them.
- **Each search considers up to 1,000 hotels.** Measured: the rates request takes ~9-13 s whatever the batch size,
  and 1,000 adds about 2 s over 50.

Requirements with no matching amenity word (e.g. an EV charger) are shown as a note instead of being dropped.

## Evaluation

21 fixed requests (`evals/queries.jsonl`, readable in `evals/CASES.md`) run through the real `run_search` on the
local Montreal data, twice each, with today fixed to 2026-12-03. Fixed data means a score change comes from a
change in the agent, not from prices or availability moving.

| Metric | Baseline | **v1 (fixes)** | How it is graded |
|---|---|---|---|
| **pass** | **90.5%** | **100%** | All checks below, plus the expected outcome and hotels |
| filters | 95.2% | 100% | Code: Claude's filters against the case's expected fields |
| clarify | 95.2% | 100% | Code: asked a question if and only if needed |
| constraints | 100% | 100% | Code: every hotel shown meets the expected budget and amenities, read from the data |
| grounding | 100% | 100% | Code: no invented hotel, nothing cited outside the results |
| **faithful** | **77.0%** | **91.3%** | Judge (Sonnet 5.5): share of reasons fully supported by the hotel's data |

Both on Haiku 4.5. v1 fixed the 4 problems the baseline found (an empty-area bug, "$" read as USD, unnecessary
questions, overclaims in reasons); the faithfulness gain is +16 points, beyond the noise. Details in
[`evals/BASELINE.md`](evals/BASELINE.md). A full run costs about $0.48.

How the eval is kept honest:

- **The graders are tested:** an oracle built from each case's expected answer, using the real ranking on the
  real data, must pass all 21 cases; an empty run must fail all of them.
- **The judge is tested:** 15 reasons with known verdicts (`evals/judge_checks.jsonl`), including subtle bad
  ones ("calm" for a non-quiet hotel, "breakfast included") and honest good ones ("lacks quiet", "within budget").
  It agrees with all 15. The first judge was too strict; its mistakes became new checks.
- **Errors are not zeros:** API errors and timeouts go to `errors.jsonl`, never into the score.
- **The harness is locked:** the runner, graders, judge and cases are fingerprinted; after any change the runner
  refuses to run until the owner re-approves with `--approve-harness`.

```bash
uv run --env-file .env python -m evals.run_eval --variant v1   # measure a change against the baseline
uv run python -m evals.cases                                    # regenerate CASES.md after editing cases
```

## Planned layout

```
src/hotel_agent/
  cli.py            # command-line entry point; shows results and asks clarifying questions
  agent.py          # orchestrator, call 1 (understand), call 2 (explain), grounding
  models.py         # Pydantic models (SearchFilters, Hotel, Reason) and the word lists
  validation.py     # checks the schema cannot express: prices, guests, date order, past dates
  ranking.py        # hard filters, deterministic score, top 5
  geo.py            # distances, for matching LiteAPI hotels to an area by radius
  session.py        # later: the last search, for follow-ups
  providers/
    base.py         # HotelProvider interface
    fixture.py      # local JSON dataset
    liteapi.py      # stage 5: LiteAPI client, the source for real searches
offline/
  tag_hotels.py     # stage 7: tags hotels from their descriptions
data/hotels.json    # fixture dataset for tests and evals
evals/
  queries.jsonl       # 21 test requests with expected answers (CASES.md is the readable version)
  cases.py            # loads cases, generates CASES.md
  grading.py          # code graders: filters, clarify, constraints, grounding
  judge.py            # Sonnet 5.5 faithfulness judge; judge_checks.jsonl validates it
  run_eval.py         # runner: concurrent, resumable, harness-locked; outputs in .claude/hillclimb/
  BASELINE.md         # the recorded baseline and what failed
tests/              # unit tests; the agent is tested with a fake Claude client
pyproject.toml
.env.example        # names the keys you need, with no values
```

About 25 files in all, counting the empty `__init__.py` files and the tests.

## Tech stack

- Python, managed with [uv](https://docs.astral.sh/uv/) and `pyproject.toml`
- [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python): Claude Haiku 4.5 (`claude-haiku-4-5`)
  for tool calling and structured output, chosen for low cost and latency so evals can run often
- Pydantic for validation, pytest for tests, ruff for linting and formatting, pyright for type checking
- Code style: readable over short. Dense one-line comprehensions are written as plain loops.

## Setup

You need [uv](https://docs.astral.sh/uv/) installed. It installs the right Python version for you.

```bash
uv sync                      # create .venv and install dependencies from uv.lock
uv run pytest                # run the tests
uv run ruff check .          # lint
uv run ruff format --check . # check formatting (drop --check to apply it)
uv run pyright               # type check
```

The tests above need no API key: Claude and LiteAPI are replaced by fakes. To search for real, copy
`.env.example` to `.env` (never committed) and fill in `ANTHROPIC_API_KEY` and `LITEAPI_KEY` (a free sandbox
key from connect.nuitee.com), then load it with `--env-file`:

```bash
cp .env.example .env
uv run --env-file .env hotel-search 'a quiet hotel in Old Montreal under $200 with a gym for next weekend'
uv run --env-file .env hotel-search --provider fixture '...'   # local Montreal test data, no LiteAPI key
uv run --env-file .env pytest -m live   # real Claude and LiteAPI calls; about $0.02 per run
```

A search makes two Claude calls (understand, explain), about $0.004 with Haiku 4.5, plus one $0.01 place lookup
when an area is named.

## Web UI

![The web UI on the local test data](docs/web-ui.jpg)

```bash
uv run --env-file .env hotel-search-web   # then open http://127.0.0.1:8000
```

A single page (plain HTML, CSS and JS in `web/`, no build step) served by a small FastAPI app
(`src/hotel_agent/web.py`). Its design is fixed in [`DESIGN-BRIEF.md`](DESIGN-BRIEF.md).

- **Live progress:** the search streams its real steps (understanding, finding hotels, explaining) as
  newline-delimited JSON, so the page never shows a fake timer.
- **Clarifying questions:** when Claude asks for the dates or the city, the search pauses in a background thread
  until the answer arrives as a second request, then resumes the same search. Sessions live in memory (one server
  process), expire after 5 minutes, and at most 10 run at once.
- **Data rules on screen:** every value comes from the data; only the "Why it fits" sentence is Claude's, and it
  is labelled so. Real hotel photos come from LiteAPI (https only); test hotels have none, and nothing is invented.
  All server text is inserted as plain text, never as HTML.
- **Switch Live / Test data** in the top bar: Live needs `LITEAPI_KEY`; Test data searches the 30 local hotels.
- **Local only:** the server binds to `127.0.0.1` and keeps the API keys; it has no login or hosting setup, so it
  is not ready to put on the public internet.
- **Checked:** 8 widths from 360 to 1920px, light and dark, with and without reduced motion: no horizontal scroll,
  44px tap targets, visible focus, no console errors. The API has its own tests (`tests/test_web.py`).

## Roadmap

- [x] Design and README
- [x] Stage 1: project skeleton, models, fixture dataset, provider interface, tests
- [x] Stage 2: deterministic filtering and ranking, with unit tests
- [x] Stage 3: agent loop (tool call → validate → retry → clarify)
- [x] Stage 4: explanations, grounding check, CLI output
- [x] Stage 5: LiteAPI provider; real searches use live data from here on
- [x] Stage 6: eval set, runner and eval judge on the fixture data, with a recorded baseline
- [ ] Stage 7: attribute tagger, so soft preferences such as "quiet" work on LiteAPI hotels
- [ ] Later: follow-up searches, review summaries
- [ ] Stretch: HTTP API and a small web UI
