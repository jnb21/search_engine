"""Load the eval cases and render them as a readable table (CASES.md) for review.

Run `uv run python -m evals.cases` to regenerate CASES.md after editing queries.jsonl.
"""

import json
from pathlib import Path

CASES_PATH = Path(__file__).parent / "queries.jsonl"
CASES_MD_PATH = Path(__file__).parent / "CASES.md"


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    cases = []
    for line in path.read_text().splitlines():
        if line.strip():
            cases.append(json.loads(line))
    return cases


def render_markdown(cases: list[dict]) -> str:
    lines = [
        "# Eval cases",
        "",
        "Generated from `queries.jsonl` by `uv run python -m evals.cases`. Do not edit by hand.",
        "Today is fixed to Thursday 2026-12-03: next weekend = Dec 11-13, this weekend = Dec 4-6.",
        "Only the fields listed under *Expected filters* are checked for each case.",
        "",
        "| id | tags | request | must ask? | outcome |",
        "|---|---|---|---|---|",
    ]
    for case in cases:
        expected = case["expected"]
        lines.append(
            f"| {case['id']} | {', '.join(case['tags'])} | {case['request']} | "
            f"{_must_ask_label(expected['must_ask'])} | {expected['outcome']} |"
        )

    for case in cases:
        expected = case["expected"]
        lines += [
            "",
            f"## {case['id']} ({', '.join(case['tags'])})",
            "",
            "````text",
            case["request"],
            "````",
        ]
        if case["answers"]:
            lines.append("")
            lines.append("Scripted answers if Claude asks: " + " / ".join(case["answers"]))
        lines += ["", "Expected filters:", ""]
        for key, value in expected["filters"].items():
            lines.append(f"- `{key}`: `{json.dumps(value, ensure_ascii=False)}`")
        extras = []
        if "top_ids" in expected:
            extras.append(f"top results in this order: {', '.join(expected['top_ids'])}")
        if "include_ids" in expected:
            extras.append(f"results include: {', '.join(expected['include_ids'])}")
        if "unsupported_contains" in expected:
            extras.append(f"unsupported requests mention: `{expected['unsupported_contains']}`")
        for extra in extras:
            lines.append(f"- {extra}")
    return "\n".join(lines) + "\n"


def _must_ask_label(must_ask: bool | None) -> str:
    if must_ask is None:
        return "either"
    return "yes" if must_ask else "no"


if __name__ == "__main__":
    CASES_MD_PATH.write_text(render_markdown(load_cases()))
    print(f"wrote {CASES_MD_PATH}")
