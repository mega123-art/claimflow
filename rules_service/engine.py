# The rules engine. It reads the two YAML tables and decides.
# No AI here. Money is kept as Decimal, so there are no rounding surprises.

from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

FOLDER = Path(__file__).parent


# What the YAML files must look like. A typo stops the service at startup.
class CoverageRow(BaseModel):
    model_config = ConfigDict(extra="forbid")  # unknown words are errors

    id: str
    tier: str
    limit: Decimal = Field(gt=0)
    deductible: Decimal = Field(ge=0)


class CoverageTable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    coverage: list[CoverageRow] = Field(min_length=1)


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    field: Literal["amount", "dispute", "past_claims", "missing_documents"]
    op: Literal[">", "=="]
    value: StrictBool | StrictInt
    verdict: Literal["ADJUSTER_REVIEW", "SIU_FRAUD_HOLD"]
    reason: str


class FraudTable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    rules: list[Rule] = Field(min_length=1)


def load_yaml(name):
    with open(FOLDER / name, encoding="utf-8") as file:
        return yaml.safe_load(file)


COVERAGE = CoverageTable(**load_yaml("claim_eligibility.yaml"))
FRAUD = FraudTable(**load_yaml("fraud_escalation.yaml"))


def matches(rule, facts):
    """Check one rule. Only these two comparisons exist (never eval)."""
    actual = facts[rule.field]

    if rule.op == ">":
        return actual > rule.value
    return actual == rule.value


def decide(tier, amount, dispute, past_claims, missing_documents=0):
    amount = Decimal(str(amount))
    reasons = []
    rule_ids = []
    verdicts = []
    payout = Decimal("0")

    # 1. Find the coverage row (there must be exactly one)
    rows = []
    for row in COVERAGE.coverage:
        if row.tier == tier:
            rows.append(row)

    if len(rows) != 1:
        reasons.append("Policy not found or plan is unknown")
        verdicts.append("ADJUSTER_REVIEW")

    if amount <= 0:
        reasons.append("Amount is missing")
        verdicts.append("ADJUSTER_REVIEW")

    # 2. Work out the payout
    if len(rows) == 1 and amount > 0:
        row = rows[0]
        rule_ids.append(row.id)
        payout = min(amount, row.limit) - row.deductible

        if payout <= 0:
            payout = Decimal("0")
            reasons.append("Nothing to pay after the deductible")
            verdicts.append("ADJUSTER_REVIEW")

    # 3. Check every escalation rule
    facts = {
        "amount": amount,
        "dispute": dispute,
        "past_claims": past_claims,
        "missing_documents": missing_documents,
    }
    for rule in FRAUD.rules:
        if matches(rule, facts):
            rule_ids.append(rule.id)
            reasons.append(rule.reason)
            verdicts.append(rule.verdict)

    # 4. The strongest verdict wins
    if "SIU_FRAUD_HOLD" in verdicts:
        verdict = "SIU_FRAUD_HOLD"
    elif verdicts:
        verdict = "ADJUSTER_REVIEW"
    else:
        verdict = "FAST_TRACK"
        reasons.append("All checks passed")

    return {
        "verdict": verdict,
        "reasons": reasons,
        "rule_ids": rule_ids,
        "rules_version": COVERAGE.version + "/" + FRAUD.version,
        "payout": str(payout),
    }
