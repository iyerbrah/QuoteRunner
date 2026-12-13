"""
Appetite matching: which carriers to send this submission to. Plain Python, no LLM.

Each carrier publishes an appetite guide (app/carriers/*: APPETITE). For each
carrier, every rule that applies to this business is checked against the
approved application:

  send    every rule passes
  skip    a rule fails (the broker sees which one, in the carrier's words)
  unsure  no rule fails, but one needs a fact we don't have, or can't judge
          our value (a "general small business" for a carrier that writes
          retail and offices only)

The broker sees the reasons and can override any decision before submitting.
Carriers' private rules are stricter than their guides, so "send" can still
end in a decline; "skip" never loses a quote (evals/appetite_eval.py checks).
"""

from typing import Literal

from pydantic import BaseModel

from app.agent.intake import format_value, label
from app.carriers import CARRIERS, AppetiteRule

Verdict = Literal["send", "skip", "unsure"]


class RuleResult(BaseModel):
    text: str
    result: Literal["pass", "fail", "unknown"]
    fact: str = ""          # e.g. "Tallest roof worked on (ft): 45"


class Match(BaseModel):
    carrier: str
    carrier_name: str
    decision: Verdict
    reasons: list[str]      # the failing (or unknown) rules, in the carrier's words
    rules: list[RuleResult]


def applies(rule: AppetiteRule, answers: dict) -> bool:
    return all(answers.get(field) in values for field, values in rule.when.items())


def check_rule(rule: AppetiteRule, answers: dict) -> RuleResult:
    if rule.field not in answers:
        return RuleResult(text=rule.text, result="unknown", fact=f"{label(rule.field)}: not known")
    value = answers[rule.field]
    fact = f"{label(rule.field)}: {format_value(rule.field, value)}"
    if value in rule.unsure_values:
        return RuleResult(text=rule.text, result="unknown", fact=fact)
    ok = {"in": lambda: value in rule.value,
          "not_in": lambda: value not in rule.value,
          "<=": lambda: value <= rule.value,
          ">=": lambda: value >= rule.value,
          "is": lambda: value is rule.value}[rule.op]()
    return RuleResult(text=rule.text, result="pass" if ok else "fail", fact=fact)


def match(answers: dict) -> list[Match]:
    out = []
    for carrier in CARRIERS.values():
        results = [check_rule(rule, answers) for rule in carrier.appetite if applies(rule, answers)]
        failed = [r for r in results if r.result == "fail"]
        unknown = [r for r in results if r.result == "unknown"]
        if failed:
            decision, reasons = "skip", [f"{r.text} ({r.fact})" for r in failed]
        elif unknown:
            decision, reasons = "unsure", [f"{r.text} ({r.fact})" for r in unknown]
        else:
            decision, reasons = "send", []
        out.append(Match(carrier=carrier.slug, carrier_name=carrier.name, decision=decision, reasons=reasons,
                         rules=results))
    return out


def default_selection(matches: list[Match]) -> list[str]:
    """What's ticked before the broker changes anything: the carriers to send to."""
    return [m.carrier for m in matches if m.decision == "send"]
