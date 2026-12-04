# Eval baseline

The reference numbers for the agent as of stage 6. Any later change (prompt, model, ranking weights)
is run as a new variant (`--variant v1`) and compared against these.

**Setup:** 21 cases × 2 runs on the local Montreal data, today fixed to Thu 2026-12-03.
Agent: `claude-haiku-4-5`. Judge: `claude-sonnet-5-5` (rubric v2, agrees with 15/15 known verdicts in
`judge_checks.jsonl`). Harness `e70033653b0f`. Run 2026-12-04: 42 runs, 0 errors, **$0.48**, 85 s.

## Headline

| Metric | Score | 95% interval | What it checks |
|---|---|---|---|
| **pass** | **90.5%** (38/42) | ±8.9 | Every check below passes, plus the expected outcome and hotels |
| filters | 95.2% | ±6.4 | Claude's filters match the case: place, dates, budget, currency, guests, exact amenities and preferences |
| clarify | 95.2% | ±6.4 | Asked a question if and only if needed |
| constraints | 100% | ±0 | No hotel shown breaks the expected budget or amenities |
| grounding | 100% | ±0 | No invented hotel, nothing cited outside the results |
| **faithful** | **77.0%** | ±13.6 | Share of Claude's reasons the judge finds fully supported by the hotel's data (37 judged runs) |

17 of 21 cases pass in both runs. All 4 failures happened in only one of the two runs: the agent is
flaky, which a single run per case would have hidden.

| Category | pass | faithful |
|---|---|---|
| understand (12 cases) | 88% | 73% |
| clarify (4) | 88% | 85% |
| constraints (3) | 100% | 95% |
| edge (2) | 100% | 50% (1 case judged) |

Per run: median **$0.013** (judge included) and **5.6 s**, 2 Claude calls; 10 questions in 42 runs.

## What failed (real agent problems, to fix and measure as v1)

1. **Empty area bug (c10):** Claude sent `area: ""` instead of `null`. Code treats `""` as a requested area,
   so every hotel would be described as outside it. Fix in code: turn empty strings into `None`.
2. **"$" read as USD (c04, 1 of 2 runs):** "$300 total" became USD, so the search hit the currency refusal.
3. **Unnecessary questions (c07, c16, 1 of 2 runs each):** "which year for January 2?" and "I assume Dec 11-13,
   is that correct?".
4. **Overclaims in reasons (about 30 of 34 judge objections):** "soundproof" for "thick walls keep rooms silent"
   (10 times, one hotel); "free internet" (the data says wifi); prices stated when the request has a total
   budget; "breakfast/valet included"; small embellishments ("boutique", "premium").

## v1: the fixes (2026-12-04)

Same harness (`e70033653b0f`), same cases, same judge; only the agent changed. 42 runs, 0 errors, $0.48, 81 s.

| Metric | Baseline | **v1** |
|---|---|---|
| **pass** | 90.5% | **100%** (42/42) |
| filters | 95.2% | **100%** |
| clarify | 95.2% | **100%** |
| constraints | 100% | 100% |
| grounding | 100% | 100% |
| **faithful** | 77.0% | **91.3%** |

- **All 4 failures fixed, in both runs:** c10 empty area, c04 "$" as USD, c07 year question, c16 confirmation question.
- **The faithfulness gain is beyond the noise:** compared case by case (19 cases judged in both), 11 improved, 2 got worse,
  6 stayed the same; mean +16.3 points, paired 95% interval ±12.6.
- **No regressions:** reasons are not vaguer (median 13 -> 14 words); cost $0.481 -> $0.483; median latency 5.6 -> 5.9 s;
  questions 10 -> 6 in total (fewer unnecessary ones; every must-ask case still asks).
- **What changed:** an empty `area` becomes `None` and an empty `city` is a validation error (code); prompt rules for "$" as
  the local currency, dates without a year, and no confirmation questions; explanation rules to describe a hotel in its
  record's own words (no "soundproof", "free internet", "included"), with no numbers even when the budget is a total.
- **Still open (13 judge objections):** mostly borderline ("not designed for families" for a hotel that just lacks the tag,
  "wheelchair accessible" for "accessible, step-free"); a few real ("indoor" pool, EV charging "not available" when it is
  only not listed).

## Known eval noise

- About 2 of the 34 judge objections are the judge listing a non-issue ("no issue except none"), about 1 point.
- The noise floor at 21×2 is about ±9 points on pass and ±14 on faithful: smaller changes need more runs.

## History

- **Judge v1 baseline (archived):** pass 95.2%, faithful 74.6%. About half of its objections were the judge being
  too strict ("within budget" counted as a price claim; "peaceful" rejected for a hotel tagged quiet; calling
  a claim acceptable yet failing it). Rubric v2 fixed these, each with a new judge check.
- **c12** ("from the 18th to the 20th") now accepts either asking for the month or assuming December.

## Re-run

```bash
uv run --env-file .env python -m evals.run_eval --variant v1        # after a change; ~$0.48, ~1.5 min
node <claude-api skill>/shared/evals/report/build-report-lite.mjs .claude/hillclimb/hotel-search/
```
