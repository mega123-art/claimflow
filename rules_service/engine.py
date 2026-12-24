# The rules engine. It reads the two YAML tables and decides.
# No AI here.

from pathlib import Path

import yaml

FOLDER = Path(__file__).parent


def load_yaml(name):
    with open(FOLDER / name, encoding="utf-8") as file:
        return yaml.safe_load(file)


COVERAGE = load_yaml("claim_eligibility.yaml")
FRAUD = load_yaml("fraud_escalation.yaml")


def matches(rule, facts):
    """Check one rule. We only allow these two comparisons (never eval)."""
    actual = facts[rule["field"]]

    if rule["op"] == ">":
        return actual > rule["value"]
    if rule["op"] == "==":
        return actual == rule["value"]

    raise ValueError("Unknown op in rule " + rule["id"])


def decide(tier, amount, dispute, past_claims):
    reasons = []
    rule_ids = []
    verdicts = []
    payout = 0

    # 1. Find the coverage row (there must be exactly one)
    rows = []
    for row in COVERAGE["coverage"]:
        if row["tier"] == tier:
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
        rule_ids.append(row["id"])
        payout = min(amount, row["limit"]) - row["deductible"]

        if payout <= 0:
            payout = 0
            reasons.append("Nothing to pay after the deductible")
            verdicts.append("ADJUSTER_REVIEW")

    # 3. Check every escalation rule
    facts = {"amount": amount, "dispute": dispute, "past_claims": past_claims}
    for rule in FRAUD["rules"]:
        if matches(rule, facts):
            rule_ids.append(rule["id"])
            reasons.append(rule["reason"])
            verdicts.append(rule["verdict"])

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
        "rules_version": COVERAGE["version"] + "/" + FRAUD["version"],
        "payout": payout,
    }
