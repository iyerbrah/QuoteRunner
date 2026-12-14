"""The pinned model is the one the bake-off chose."""

import json
from pathlib import Path

from app import config

REPORTS = Path(__file__).parent.parent / "evals" / "reports"


def test_the_pinned_model_is_the_bake_offs_choice():
    selection = json.loads((REPORTS / "model-selection.json").read_text())
    assert selection["chosen"] == {"model": config.PRODUCTION_MODEL, "reasoning": config.PRODUCTION_REASONING}


def test_the_choice_is_the_cheapest_candidate_that_passed():
    selection = json.loads((REPORTS / "model-selection.json").read_text())
    passed = [c for c in selection["candidates"] if c["passed"]]

    def price(c):
        return c["prices_per_1m"]["input"] + c["prices_per_1m"]["output"]
    assert min(passed, key=price)["model"] == selection["chosen"]["model"]
