# Tests for the rules. Run with: uv run pytest

from decimal import Decimal

from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

from rules_service.app import app
from rules_service.engine import decide


def test_small_clean_claim_is_fast_tracked():
    result = decide("premium", 18000, False, 0)
    assert result["verdict"] == "FAST_TRACK"
    assert result["payout"] == "13000"


def test_amount_limit_edge():
    assert decide("premium", 50000, False, 0)["verdict"] == "FAST_TRACK"
    assert decide("premium", 50001, False, 0)["verdict"] == "ADJUSTER_REVIEW"


def test_past_claims_edge():
    assert decide("premium", 18000, False, 2)["verdict"] == "FAST_TRACK"
    assert decide("premium", 18000, False, 3)["verdict"] == "SIU_FRAUD_HOLD"


def test_deductible_edge():
    assert decide("basic", 5000, False, 0)["verdict"] == "ADJUSTER_REVIEW"
    assert decide("basic", 5001, False, 0)["payout"] == "1"


def test_payout_is_capped_at_the_limit():
    assert decide("basic", 999999, False, 0)["payout"] == "95000"


def test_dispute_needs_a_human():
    result = decide("premium", 18000, True, 0)
    assert result["verdict"] == "ADJUSTER_REVIEW"
    assert "ESC-DISPUTE" in result["rule_ids"]


def test_unknown_plan_needs_a_human():
    assert decide("gold", 18000, False, 0)["verdict"] == "ADJUSTER_REVIEW"


def test_missing_amount_needs_a_human():
    assert decide("basic", 0, False, 0)["verdict"] == "ADJUSTER_REVIEW"


def test_fraud_hold_wins_over_review():
    assert decide("basic", 90000, True, 5)["verdict"] == "SIU_FRAUD_HOLD"


# Hypothesis tries many random claims for us
@given(
    tier=st.sampled_from(["basic", "standard", "premium", "gold"]),
    amount=st.integers(min_value=0, max_value=10_000_000),
    dispute=st.booleans(),
    past_claims=st.integers(min_value=0, max_value=20),
)
def test_risky_claims_are_never_fast_tracked(tier, amount, dispute, past_claims):
    result = decide(tier, amount, dispute, past_claims)

    assert Decimal(result["payout"]) >= 0
    if amount > 50000 or dispute or past_claims > 2 or tier == "gold":
        assert result["verdict"] != "FAST_TRACK"


def test_service_works_and_rejects_bad_input():
    client = TestClient(app)
    good = {"tier": "premium", "amount": 18000, "dispute": False, "past_claims": 0}

    response = client.post("/InsuranceClaimDecision", json=good)
    assert response.json()["verdict"] == "FAST_TRACK"

    bad = dict(good, amount=-5)
    assert client.post("/InsuranceClaimDecision", json=bad).status_code == 422
