"""Run the eval: every case through the real run_search on the local data, graded and recorded.

    uv run --env-file .env python -m evals.run_eval --pilot --cases c01,c13 --reps 1
    uv run --env-file .env python -m evals.run_eval              # baseline, all cases x 2 runs

Writes .claude/hillclimb/hotel-search/<variant>/results.jsonl (one row per case and run, written
as each finishes), traces/<id>_rep<k>.json (the full exchange) and errors.jsonl (harness
failures, never scored as zero). Re-running resumes: finished (case, run) pairs are skipped.

Harness check: the runner, graders, judge and cases are fingerprinted in _state.json. If any of
them change, it refuses to run until the user re-approves with --approve-harness, so the
grading cannot be quietly changed to improve a score. --pilot runs skip the check and write to a
separate directory.
"""

import argparse
import hashlib
import json
import math
import random
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import date
from pathlib import Path
from typing import Any

import anthropic

from evals.cases import load_cases
from evals.grading import RunRecord, grade_run
from evals.judge import JudgeError, JudgeItem, judge
from hotel_agent.agent import MODEL, SearchResult, UnderstandingFailed, run_search
from hotel_agent.models import Hotel, SearchFilters
from hotel_agent.providers.base import UnsupportedCurrencyError
from hotel_agent.providers.fixture import FixtureProvider

ROOT = Path(__file__).resolve().parents[1]
FLOW_DIR = ROOT / ".claude" / "hillclimb" / "hotel-search"
PILOT_DIR = ROOT / ".claude" / "hillclimb" / "hotel-search-pilot"
TODAY = date(2026, 12, 3)  # fixed, so "next weekend" always means Dec 11-13
HARNESS_PATHS = [
    "evals/run_eval.py",
    "evals/grading.py",
    "evals/judge.py",
    "evals/cases.py",
    "evals/queries.jsonl",
    "evals/judge_checks.jsonl",
]
MAX_ATTEMPTS = 4  # per API call, with jittered backoff on rate limits and overload

METRICS = [
    {"id": "pass", "label": "pass", "kind": "binary"},
    {"id": "filters", "label": "filters", "kind": "binary"},
    {"id": "clarify", "label": "clarify", "kind": "binary"},
    {"id": "constraints", "label": "constraints", "kind": "binary"},
    {"id": "grounding", "label": "grounding", "kind": "binary"},
    {"id": "faithful", "label": "faithful", "kind": "float", "scale": 1},
]
PERF_FIELDS = [
    {"id": "cost_usd", "label": "cost", "unit": "$"},
    {"id": "latency_s", "label": "latency", "unit": "s"},
    {"id": "questions_asked", "label": "questions"},
    {"id": "claude_calls", "label": "calls"},
]
# $ per million tokens (input, output). One table, used for every row and the summary.
PRICES = {"claude-haiku-4-5": (1.0, 5.0), "claude-sonnet-5-5": (2.0, 10.0)}


class HarnessError(Exception):
    """A failure that is not the agent's fault: never scored, written to errors.jsonl."""

    def __init__(self, failure_class: str, message: str, retries: int = 0) -> None:
        super().__init__(message)
        self.failure_class = failure_class
        self.retries = retries


class Recorder:
    """Wraps messages.create: retries with jitter, checks the served model, records each call."""

    def __init__(self, create: Any, requested_model: str) -> None:
        self._create = create
        self.requested_model = requested_model
        self.calls: list[dict[str, Any]] = []
        self.retries = 0

    def __call__(self, **request: Any) -> Any:
        started = time.perf_counter()
        response = self._create_with_retries(request)
        if not response.model.startswith(request["model"]):
            raise HarnessError(
                "model_mismatch", f"asked for {request['model']}, served {response.model}"
            )
        # Snapshot the messages: the agent keeps appending to the same list after this call.
        snapshot = dict(request, messages=list(request["messages"]))
        self.calls.append(
            {
                "request": snapshot,
                "response": response,
                "latency_s": time.perf_counter() - started,
            }
        )
        return response

    def _create_with_retries(self, request: dict[str, Any]) -> Any:
        attempt = 1
        while True:
            try:
                return self._create(**request)
            except (
                anthropic.RateLimitError,
                anthropic.InternalServerError,
                anthropic.APIConnectionError,
            ) as error:
                if attempt == MAX_ATTEMPTS:
                    raise HarnessError("api_error", str(error), self.retries) from error
                self.retries += 1
                time.sleep(min(30, 2**attempt) * random.uniform(0.5, 1.5))
                attempt += 1

    def usage(self) -> dict[str, int]:
        total = {"input_tokens": 0, "output_tokens": 0}
        for call in self.calls:
            total["input_tokens"] += call["response"].usage.input_tokens
            total["output_tokens"] += call["response"].usage.output_tokens
        return total


class RecordingProvider:
    """The real FixtureProvider, remembering the filters it was asked to search with."""

    def __init__(self, inner: FixtureProvider) -> None:
        self._inner = inner
        self.filters: SearchFilters | None = None

    def search(self, filters: SearchFilters) -> list[Hotel]:
        self.filters = filters
        return self._inner.search(filters)


def run_case(
    case: dict[str, Any],
    model: str,
    client: anthropic.Anthropic,
    hotels_by_id: dict[str, Hotel],
    area_list: dict[str, list[str]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One run of one case: the real entry point, then programmatic grading and the judge."""
    agent = Recorder(client.messages.create, model)
    provider = RecordingProvider(FixtureProvider())
    questions: list[str] = []
    answers = list(case["answers"])

    def ask_user(question: str) -> str:
        questions.append(question)
        return answers.pop(0) if answers else "I don't know."

    started = time.perf_counter()
    result: SearchResult | None = None
    try:
        result = run_search(
            case["request"], TODAY, agent, ask_user, provider, known_areas=area_list, model=model
        )
        outcome = "results" if result.items else "no_results"
    except UnderstandingFailed:
        outcome = "understanding_failed"
    except UnsupportedCurrencyError:
        outcome = "unsupported_currency"
    latency = time.perf_counter() - started

    hotel_ids: list[str] = []
    if result is not None:
        for item in result.items:
            hotel_ids.append(item.ranked.hotel.id)
    run = RunRecord(
        outcome=outcome,
        filters=result.filters if result is not None else provider.filters,
        hotel_ids=hotel_ids,
        dropped_ids=result.dropped_ids if result is not None else [],
        questions=questions,
    )
    grade, explanation = grade_run(case, run, hotels_by_id)

    judge_meta: dict[str, Any] = {"judge_model": None, "judge_usage": None}
    judge_turn = None
    faithful, judge_note, fallback_count = _judge_reasons(case, result, client)
    grade["faithful"] = faithful["score"]
    if faithful["claims"]:
        explanation["faithful"] = judge_note
    if faithful["model"] is not None:
        judge_meta = {"judge_model": faithful["model"], "judge_usage": faithful["usage"]}
        judge_turn = {"role": "assistant", "name": "judge", "content": faithful["raw"]}

    usage = agent.usage()
    row = {
        "prompt_id": case["id"],
        "prompt": case["request"],
        "tags": case["tags"],
        "status": "ok",
        "stop_reason": agent.calls[-1]["response"].stop_reason if agent.calls else None,
        "grade": grade,
        "explanation": explanation,
        "model": agent.calls[0]["response"].model if agent.calls else model,
        "usage": usage,
        **judge_meta,
        "cost_usd": round(_cost(model, usage) + _cost_judge(judge_meta), 6),
        "latency_s": round(latency, 2),
        "questions_asked": len(questions),
        "claude_calls": len(agent.calls),
        "retries": agent.retries,
        "meta": {
            "outcome": outcome,
            "hotel_ids": hotel_ids,
            "dropped_ids": run.dropped_ids,
            "questions": questions,
            "filters": run.filters.model_dump(mode="json") if run.filters else None,
            "fallback_reasons": fallback_count,
        },
    }
    trace = _trace(agent.calls)
    if judge_turn is not None:
        trace.append(judge_turn)
    return row, trace


def _judge_reasons(
    case: dict[str, Any], result: SearchResult | None, client: anthropic.Anthropic
) -> tuple[dict[str, Any], str, int]:
    """Judge Claude's reasons, not code-written fallbacks. Score None if nothing to judge."""
    empty = {"score": None, "claims": False, "model": None, "usage": None, "raw": ""}
    if result is None or not result.items:
        return empty, "", 0

    items = []
    fallback_count = 0
    for item in result.items:
        if item.reason_source != "claude":
            fallback_count += 1
            continue
        ranked = item.ranked
        basis = None
        if ranked.area_matched is not None:
            basis = "name" if ranked.hotel.area is not None else "distance"
        items.append(
            JudgeItem(
                hotel=ranked.hotel,
                reason=item.reason,
                matched_preferences=list(ranked.matched_preferences),
                preferences_checked=ranked.hotel.tags is not None,
                area_matched=ranked.area_matched,
                area_match_basis=basis,
            )
        )
    if not items:
        return empty, "", fallback_count

    judge_create = Recorder(client.beta.messages.create, "claude-sonnet-5-5")
    try:
        verdict = judge(case["request"], result.filters, items, judge_create)
    except JudgeError as error:
        raise HarnessError("judge_error", str(error)) from error

    supported = 0
    notes = []
    by_id = {}
    for found in verdict.verdicts:
        by_id[found.hotel_id] = found
    for item in items:
        found = by_id.get(item.hotel.id)
        if found is not None and found.supported:
            supported += 1
        else:
            claims = found.unsupported_claims if found else ["no verdict returned"]
            notes.append(f"{item.hotel.id}: {'; '.join(claims)}")
    raw = json.dumps([vars(found) for found in verdict.verdicts], indent=2, ensure_ascii=False)
    return (
        {
            "score": supported / len(items),
            "claims": bool(notes),
            "model": verdict.model,
            "usage": verdict.usage,
            "raw": raw,
        },
        " | ".join(notes),
        fallback_count,
    )


def _trace(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The exchange as system / user / tool_call / tool_result / assistant turns."""
    turns: list[dict[str, Any]] = []
    previous_system = None
    for call in calls:
        request, response = call["request"], call["response"]
        system = request.get("system")
        if system != previous_system:
            turns.append({"role": "system", "content": str(system)})
            previous_system = system
        last = request["messages"][-1]
        content = last["content"]
        if isinstance(content, str):
            turns.append({"role": "user", "content": content})
        else:
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    turns.append({"role": "tool_result", "content": str(block.get("content"))})
        for block in response.content:
            if block.type == "tool_use":
                turns.append(
                    {
                        "role": "tool_call",
                        "name": block.name,
                        "content": json.dumps(block.input, indent=2, ensure_ascii=False),
                    }
                )
            elif block.type == "text":
                turns.append({"role": "assistant", "content": block.text})
    return turns


def _cost(model: str, usage: dict[str, int] | None) -> float:
    if not usage:
        return 0.0
    price_in, price_out = PRICES.get(model, (0.0, 0.0))
    return (usage["input_tokens"] * price_in + usage["output_tokens"] * price_out) / 1e6


def _cost_judge(meta: dict[str, Any]) -> float:
    model = meta.get("judge_model") or ""
    for known in PRICES:
        if model.startswith(known):
            return _cost(known, meta.get("judge_usage"))
    return 0.0


def harness_sha() -> str:
    digest = hashlib.sha256()
    for relative in HARNESS_PATHS:
        digest.update(relative.encode())
        digest.update((ROOT / relative).read_bytes())
    return digest.hexdigest()


def write_state(flow_dir: Path, sha: str | None) -> None:
    state_path = flow_dir / "_state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    state.update(
        {
            "metrics": METRICS,
            "perf_fields": PERF_FIELDS,
            "prices": {model: {"in": p[0], "out": p[1]} for model, p in PRICES.items()},
            "harness_paths": HARNESS_PATHS,
        }
    )
    if sha is not None:
        state["harness_sha"] = sha
    state_path.write_text(json.dumps(state, indent=2) + "\n")


def check_harness(flow_dir: Path, approve: bool) -> None:
    state_path = flow_dir / "_state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    current = harness_sha()
    if approve:
        write_state(flow_dir, current)
        print(f"Harness approved: {current[:12]}")
        return
    if state.get("harness_sha") != current:
        print(
            "The eval harness (runner, graders, judge or cases) is new or has changed since it\n"
            "was last approved. Review the change, then re-run with --approve-harness.",
            file=sys.stderr,
        )
        sys.exit(2)


def summarize(rows: list[dict[str, Any]], errors: int, wall_s: float) -> str:
    lines = []
    for metric in METRICS:
        values = []
        for row in rows:
            value = row["grade"].get(metric["id"])
            if value is not None:
                values.append(value)
        if not values:
            continue
        mean = sum(values) / len(values)
        # 95% interval for a mean of 0/1 (or 0-1) scores; a rough guide to the noise.
        half = 1.96 * math.sqrt(max(mean * (1 - mean), 1e-9) / len(values))
        lines.append(f"  {metric['id']:12} {mean:6.1%}  ±{half:.1%}  (n={len(values)})")
    cost = 0.0
    for row in rows:
        cost += row["cost_usd"]
    lines.append(
        f"  rows {len(rows)} · errors {errors} · cost ${cost:.3f} · wall-clock {wall_s:.0f}s"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_eval")
    parser.add_argument("--variant", default="baseline", help="baseline, v1, v2, ...")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--cases", default="", help="comma-separated case ids (default: all)")
    parser.add_argument("--timeout-s", type=float, default=180)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--pilot", action="store_true", help="separate directory, no harness check")
    parser.add_argument("--approve-harness", action="store_true")
    args = parser.parse_args(argv)

    flow_dir = PILOT_DIR if args.pilot else FLOW_DIR
    variant_dir = flow_dir / args.variant
    (variant_dir / "traces").mkdir(parents=True, exist_ok=True)
    if args.pilot:
        write_state(flow_dir, None)
    else:
        check_harness(flow_dir, args.approve_harness)
        if args.approve_harness:
            return 0

    cases = load_cases()
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [case for case in cases if case["id"] in wanted]

    results_path = variant_dir / "results.jsonl"
    errors_path = variant_dir / "errors.jsonl"
    done = set()
    if results_path.exists():
        for line in results_path.read_text().splitlines():
            row = json.loads(line)
            done.add((row["prompt_id"], row["rep"]))

    fixture = FixtureProvider()
    area_list = fixture.areas_by_city()
    hotels_by_id = {}
    for hotel in fixture.search(
        SearchFilters(
            city="Montreal", country_code="CA", check_in=TODAY, check_out=TODAY, currency="CAD"
        )
    ):
        hotels_by_id[hotel.id] = hotel

    client = anthropic.Anthropic(max_retries=0)  # retries happen in Recorder, so they are counted
    lock = threading.Lock()
    todo = []
    for case in cases:
        for rep in range(args.reps):
            if (case["id"], rep) not in done:
                todo.append((case, rep))
    print(f"{len(todo)} runs to do ({len(done)} already done) on {args.model} -> {variant_dir}")

    def work(case: dict[str, Any], rep: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return run_case(case, args.model, client, hotels_by_id, area_list)

    def write_error(case_id: str, rep: int, failure_class: str, message: str, retries: int) -> None:
        line = {"prompt_id": case_id, "rep": rep, "failure_class": failure_class}
        line.update({"message": message[:500], "retries": retries, "model": args.model})
        with lock, errors_path.open("a") as out:
            out.write(json.dumps(line) + "\n")

    started = time.perf_counter()
    errors = 0
    executor = ThreadPoolExecutor(max_workers=args.concurrency)
    pending: dict[Future, tuple[str, int, float]] = {}
    queue = list(todo)
    while queue or pending:
        while queue and len(pending) < args.concurrency:
            case, rep = queue.pop(0)
            pending[executor.submit(work, case, rep)] = (case["id"], rep, time.perf_counter())
        finished, _ = wait(list(pending), timeout=1, return_when=FIRST_COMPLETED)
        for future in finished:
            case_id, rep, _ = pending.pop(future)
            try:
                row, trace = future.result()
            except HarnessError as error:
                errors += 1
                write_error(case_id, rep, error.failure_class, str(error), error.retries)
                print(f"  {case_id} rep{rep}: ERROR {error.failure_class}")
                continue
            except Exception as error:  # a bug in the agent or harness: record, keep going
                errors += 1
                write_error(case_id, rep, "exception", repr(error), 0)
                print(f"  {case_id} rep{rep}: ERROR {error!r}")
                continue
            row["rep"] = rep
            with lock:
                trace_name = f"{case_id}_rep{rep}.json"
                (variant_dir / "traces" / trace_name).write_text(
                    json.dumps(trace, indent=2, ensure_ascii=False)
                )
                with results_path.open("a") as out:
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
            mark = "PASS" if row["grade"]["pass"] else "fail"
            print(f"  {case_id} rep{rep}: {mark}  ${row['cost_usd']:.4f}  {row['latency_s']}s")
        # Per-run wall-clock ceiling: a stuck run frees its slot (its thread may still finish).
        now = time.perf_counter()
        for future, (case_id, rep, began) in list(pending.items()):
            if now - began > args.timeout_s:
                pending.pop(future)
                errors += 1
                write_error(case_id, rep, "timeout", f"over {args.timeout_s}s", 0)
                print(f"  {case_id} rep{rep}: ERROR timeout")
    executor.shutdown(wait=False, cancel_futures=True)

    rows = []
    if results_path.exists():
        for line in results_path.read_text().splitlines():
            rows.append(json.loads(line))
    print(f"\n{args.variant} on {args.model}:")
    print(summarize(rows, errors, time.perf_counter() - started))
    return 0


if __name__ == "__main__":
    sys.exit(main())
