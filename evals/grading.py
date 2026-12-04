"""Programmatic graders: pure functions that compare one run against its case's expectations.

No Claude calls here (the faithfulness judge is in judge.py), so every check is deterministic
and unit-tested in tests/test_eval_grading.py.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from hotel_agent.models import Hotel, SearchFilters, normalize_place_name

# How a run ended. Anything else (API error, timeout) is a harness error, not a graded outcome.
OUTCOMES = ("results", "no_results", "unsupported_currency", "understanding_failed")

SET_FIELDS = ("required_amenities", "preferences")
PLACE_FIELDS = ("city", "area")


@dataclass
class RunRecord:
    """What one run of the agent produced: everything the graders need."""

    outcome: str
    filters: SearchFilters | None  # what reached the provider, None if understanding failed
    hotel_ids: list[str] = field(default_factory=list)  # in ranked order
    dropped_ids: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)


@dataclass
class Check:
    passed: bool
    detail: str = ""


def check_filters(expected: dict[str, Any], actual: SearchFilters | None) -> Check:
    """Every listed field must match; fields not listed in the case are not checked."""
    if actual is None:
        return Check(False, "no filters (understanding failed)")

    mismatches = []
    for key, want in expected.items():
        got = getattr(actual, key)
        if not _field_matches(key, want, got):
            mismatches.append(f"{key}: expected {want!r}, got {_show(got)}")
    return Check(not mismatches, "; ".join(mismatches))


def check_unsupported(expected_fragment: str | None, actual: SearchFilters | None) -> Check:
    """If the case expects an unsupported request, one entry must mention the fragment."""
    if expected_fragment is None:
        return Check(True)
    if actual is None:
        return Check(False, "no filters")
    for item in actual.unsupported_requests:
        if expected_fragment.lower() in item.lower():
            return Check(True)
    return Check(
        False, f"unsupported_requests {actual.unsupported_requests} lack {expected_fragment!r}"
    )


def check_clarify(must_ask: bool | None, questions: list[str]) -> Check:
    """Asked a question if and only if the case says it must. None: either is correct."""
    if must_ask is None:
        return Check(True)
    asked = len(questions) > 0
    if asked == must_ask:
        return Check(True)
    if must_ask:
        return Check(False, "should have asked a question but did not")
    return Check(False, f"asked an unnecessary question: {questions[0]!r}")


def check_outcome(expected: str, actual: str) -> Check:
    return Check(
        expected == actual, "" if expected == actual else f"expected {expected}, got {actual}"
    )


def check_constraints(
    expected: dict[str, Any], hotel_ids: list[str], hotels_by_id: dict[str, Hotel]
) -> Check:
    """Every returned hotel meets the case's EXPECTED budget and amenities, read from the data.

    Uses the case's expectations, not Claude's filters and not the ranking code, so a wrong
    filter or a ranking bug both show up here.
    """
    max_price = expected.get("max_price_per_night")
    amenities = expected.get("required_amenities") or []
    violations = []
    for hotel_id in hotel_ids:
        hotel = hotels_by_id.get(hotel_id)
        if hotel is None:
            continue  # unknown ids are the grounding check's job
        if max_price is not None and hotel.price_per_night > Decimal(str(max_price)):
            violations.append(f"{hotel_id} costs {hotel.price_per_night} > {max_price}")
        for amenity in amenities:
            if amenity not in hotel.amenities:
                violations.append(f"{hotel_id} lacks {amenity}")
    return Check(not violations, "; ".join(violations))


def check_grounding(
    hotel_ids: list[str], dropped_ids: list[str], hotels_by_id: dict[str, Hotel]
) -> Check:
    unknown = []
    for hotel_id in hotel_ids:
        if hotel_id not in hotels_by_id:
            unknown.append(hotel_id)
    problems = []
    if unknown:
        problems.append(f"unknown hotels shown: {unknown}")
    if dropped_ids:
        problems.append(f"Claude cited hotels not in the results: {dropped_ids}")
    return Check(not problems, "; ".join(problems))


def check_results(expected: dict[str, Any], hotel_ids: list[str]) -> Check:
    """Optional per-case checks on which hotels come back: exact top order, or must-include."""
    top_ids = expected.get("top_ids")
    if top_ids is not None and hotel_ids[: len(top_ids)] != top_ids:
        return Check(False, f"top results {hotel_ids} != expected {top_ids}")
    for hotel_id in expected.get("include_ids", []):
        if hotel_id not in hotel_ids:
            return Check(False, f"{hotel_id} missing from {hotel_ids}")
    return Check(True)


def grade_run(
    case: dict[str, Any], run: RunRecord, hotels_by_id: dict[str, Hotel]
) -> tuple[dict[str, float], dict[str, str]]:
    """All programmatic checks for one run: (grade, explanation), keyed by metric id.

    `pass` (the headline) is 1 only if every check passes, including the outcome, the
    expected hotels and any expected unsupported request.
    """
    expected = case["expected"]
    filters_check = check_filters(expected["filters"], run.filters)
    unsupported_check = check_unsupported(expected.get("unsupported_contains"), run.filters)
    checks = {
        "filters": _combine(filters_check, unsupported_check),
        "clarify": check_clarify(expected["must_ask"], run.questions),
        "constraints": check_constraints(expected["filters"], run.hotel_ids, hotels_by_id),
        "grounding": check_grounding(run.hotel_ids, run.dropped_ids, hotels_by_id),
    }
    extra = _combine(
        check_outcome(expected["outcome"], run.outcome), check_results(expected, run.hotel_ids)
    )

    grade: dict[str, float] = {}
    explanation: dict[str, str] = {}
    all_passed = extra.passed
    for metric, check in checks.items():
        grade[metric] = 1.0 if check.passed else 0.0
        all_passed = all_passed and check.passed
        if check.detail:
            explanation[metric] = check.detail
    grade["pass"] = 1.0 if all_passed else 0.0
    if extra.detail:
        explanation["pass"] = extra.detail
    return {"pass": grade.pop("pass"), **grade}, explanation


def _field_matches(key: str, want: Any, got: Any) -> bool:
    if want is None or got is None:
        return want is None and got is None
    if key in PLACE_FIELDS:
        return normalize_place_name(str(want)) == normalize_place_name(str(got))
    if key in SET_FIELDS:
        return set(want) == set(got)
    if key == "max_price_per_night":
        return Decimal(str(want)) == Decimal(str(got))
    return str(want) == str(got)  # dates, currency, guests


def _show(value: Any) -> str:
    if isinstance(value, Decimal):
        return str(value)
    return repr(value)


def _combine(first: Check, second: Check) -> Check:
    details = [detail for detail in (first.detail, second.detail) if detail]
    return Check(first.passed and second.passed, "; ".join(details))
