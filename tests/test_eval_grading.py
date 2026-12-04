"""The graders are code too: the oracle must pass every case, broken runs must fail."""

from datetime import date

import pytest

from evals.cases import load_cases
from evals.grading import RunRecord, check_clarify, check_constraints, check_filters, grade_run
from hotel_agent.models import SearchFilters
from hotel_agent.providers.base import UnsupportedCurrencyError
from hotel_agent.providers.fixture import FixtureProvider
from hotel_agent.ranking import rank_hotels

CASES = load_cases()
PROVIDER = FixtureProvider()
HOTELS_BY_ID = {}
for _hotel in PROVIDER.search(
    SearchFilters(
        city="Montreal",
        country_code="CA",
        check_in=date(2026, 12, 11),
        check_out=date(2026, 12, 13),
        currency="CAD",
    )
):
    HOTELS_BY_ID[_hotel.id] = _hotel


def oracle_filters(case):
    """The ideal filters for a case: its expected fields, plus defaults for the rest."""
    data = {"country_code": "CA", "currency": "CAD", "guests": 2}
    data.update(case["expected"]["filters"])
    return SearchFilters.model_validate(data)


def oracle_run(case):
    """What a perfect agent would produce, using the real provider and ranking."""
    filters = oracle_filters(case)
    questions = ["Which dates?"] if case["expected"]["must_ask"] else []
    try:
        ranked = rank_hotels(PROVIDER.search(filters), filters)
    except UnsupportedCurrencyError:
        return RunRecord("unsupported_currency", filters, questions=questions)
    ids = [item.hotel.id for item in ranked]
    return RunRecord("results" if ids else "no_results", filters, ids, questions=questions)


def test_there_are_about_20_cases_with_unique_ids():
    ids = [case["id"] for case in CASES]
    assert len(ids) == len(set(ids))
    assert 15 <= len(ids) <= 30


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_oracle_passes_every_case(case):
    run = oracle_run(case)
    if "unsupported_contains" in case["expected"]:
        assert run.filters is not None
        run.filters = run.filters.model_copy(update={"unsupported_requests": ["an EV charger"]})

    grade, explanation = grade_run(case, run, HOTELS_BY_ID)

    assert grade["pass"] == 1.0, explanation


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_null_run_fails_every_case(case):
    run = RunRecord("understanding_failed", None)

    grade, _ = grade_run(case, run, HOTELS_BY_ID)

    assert grade["pass"] == 0.0
    assert grade["filters"] == 0.0


def test_wrong_area_fails_filters():
    case = CASES[0]
    wrong = oracle_filters(case).model_copy(update={"area": "Downtown"})

    check = check_filters(case["expected"]["filters"], wrong)

    assert not check.passed
    assert "area" in check.detail


def test_accents_and_case_do_not_matter_for_places():
    case = CASES[0]
    respelled = oracle_filters(case).model_copy(update={"area": "old montréal", "city": "MONTRÉAL"})

    assert check_filters(case["expected"]["filters"], respelled).passed


def test_an_extra_invented_preference_fails():
    case = CASES[0]
    invented = oracle_filters(case).model_copy(update={"preferences": ["quiet", "historic"]})

    assert not check_filters(case["expected"]["filters"], invented).passed


def test_hotel_over_the_expected_budget_fails_constraints():
    # mtl-005 costs 200.50: over the README case's 200 budget.
    check = check_constraints({"max_price_per_night": 200}, ["mtl-001", "mtl-005"], HOTELS_BY_ID)

    assert not check.passed
    assert "mtl-005" in check.detail


def test_either_means_asking_or_not_both_pass():
    assert check_clarify(None, []).passed
    assert check_clarify(None, ["Which month?"]).passed


def test_unnecessary_question_fails_clarify():
    assert not check_clarify(False, ["How many guests?"]).passed
    assert not check_clarify(True, []).passed
    assert check_clarify(True, ["Which dates?"]).passed


def test_invented_hotel_fails_grounding():
    case = CASES[0]
    run = oracle_run(case)
    run.hotel_ids = run.hotel_ids + ["mtl-999"]

    grade, explanation = grade_run(case, run, HOTELS_BY_ID)

    assert grade["grounding"] == 0.0
    assert "mtl-999" in explanation["grounding"]
