# The supervisor, the three AI workers, the rules step and the human step.
#
#   Intake agent  - reads the claim. Has NO tools.
#   Policy agent  - has two read-only tools.
#   Comms agent   - writes the letter, only after the decision.
#   Rules step    - no AI. Calls the rules service.

import asyncio
import re
from datetime import date
from decimal import Decimal

import httpx
from langchain_core.tools import tool
from langgraph.graph import END
from langgraph.store.base import BaseStore
from langgraph.types import interrupt

import llm
import memory

RULES_URL = "http://localhost:8001/InsuranceClaimDecision"
POLICY_URL = "http://localhost:8002/policies/"
NOTIFY_URL = "http://localhost:8002/notify"

# The supervisor stops a claim that goes around in circles
MAX_STEPS = 30


async def call_api(method, url, body=None):
    """Call another service. Try 3 times, waiting a bit longer each time."""
    for attempt in range(1, 4):
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.request(method, url, json=body)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            data = response.json()
            data["retry_count"] = attempt - 1
            return data
        except httpx.HTTPError as error:
            print("Call failed, try", attempt, url, repr(error))
            if attempt < 3:
                await asyncio.sleep(attempt)
    return None


def money(value):
    """18000.0 -> "18000", 18000.5 -> "18000.50"."""
    amount = Decimal(str(max(value, 0)))
    if amount == int(amount):
        return str(int(amount))
    return str(amount.quantize(Decimal("0.01")))


# ---------- Supervisor ----------

async def supervisor(claim):
    """Counts the steps (the budget guard). choose_worker() picks who is next."""
    return {"steps": claim.get("steps", 0) + 1}


def choose_worker(claim):
    if claim["steps"] > MAX_STEPS:
        print("Too many steps, stopping this claim")
        return END

    if claim.get("extracted") is None:
        return "intake_agent"
    if claim.get("policy") is None:
        return "policy_agent"
    if claim.get("rules") is None:
        return "rules_check"

    decision = claim.get("decision")
    if decision is None:
        if claim["rules"]["verdict"] == "FAST_TRACK":
            return "comms_agent"
        return "human_review"

    if claim.get("letter") is None:
        return "comms_agent"
    if decision["action"] == "request_info":
        return "wait_for_documents"
    return END


# ---------- Workers ----------

async def intake_agent(claim):
    # Keep the first message and the last few, so the input cannot grow forever
    messages = claim["messages"]
    if len(messages) > 6:
        messages = [messages[0]] + messages[-5:]

    try:
        fields = await llm.extract_claim(messages)
    except Exception as error:
        print("Intake failed:", repr(error))
        fields = {"policy_id": "", "amount": 0, "fault_disputed": False,
                  "has_police_report": False, "incident": "", "incident_date": ""}

    # Check the AI's answer before using it
    policy_id = fields["policy_id"].strip().upper()
    if not re.fullmatch(r"POL\d+", policy_id):
        policy_id = ""
    fields["policy_id"] = policy_id
    fields["amount"] = money(fields["amount"])

    try:
        fields["incident_date"] = date.fromisoformat(fields["incident_date"]).isoformat()
    except ValueError:
        fields["incident_date"] = ""

    missing = []
    if not policy_id:
        missing.append("policy number")
    if fields["amount"] == "0":
        missing.append("repair estimate")
    if fields["fault_disputed"] and not fields["has_police_report"]:
        missing.append("police report")
    fields["missing_documents"] = missing

    print("[intake]", policy_id, "| INR", fields["amount"], "| missing:", missing)
    return {"extracted": fields}


async def policy_agent(claim, *, store: BaseStore):
    policy_id = claim["extracted"]["policy_id"]
    record = None
    if policy_id:
        record = await call_api("GET", POLICY_URL + policy_id)

    if record is None:
        print("[policy] no policy found")
        return {"policy": {}}

    profile = await memory.get_profile(store, policy_id)
    earlier = memory.claims_last_year(profile, claim["claim_id"])

    policy = dict(record)
    policy["past_claims"] = record["past_claims"] + len(earlier)
    policy["open_disputes"] = len(profile["open_dispute_ids"])

    # The tools are read-only and only work for THIS customer
    @tool
    def get_policy_details() -> dict:
        """The customer's policy plan and region."""
        return {"tier": policy["tier"], "coverage_limit_inr": policy["coverage_limit"], "region": policy["region"]}

    @tool
    def get_claim_history() -> dict:
        """Claims in the last 12 months and open disputes."""
        return {"past_claims": policy["past_claims"], "open_disputes": policy["open_disputes"]}

    try:
        answer = await llm.policy_note([get_policy_details, get_claim_history], policy)
    except Exception as error:
        print("Policy note failed:", repr(error))
        answer = {"note": "", "tools_used": [], "llm_calls": 0}
    policy.update(answer)

    if claim["extracted"]["fault_disputed"]:
        await memory.set_dispute(store, policy_id, claim["claim_id"], True)

    print("[policy]", policy["tier"], "| past claims:", policy["past_claims"])
    return {"policy": policy}


async def rules_check(claim):
    """No AI. The facts come from the intake fields and the policy API."""
    request = {
        "tier": claim["policy"].get("tier", "unknown"),
        "amount": claim["extracted"]["amount"],
        "dispute": claim["extracted"]["fault_disputed"],
        "past_claims": claim["policy"].get("past_claims", 0),
        "missing_documents": len(claim["extracted"]["missing_documents"]),
    }
    result = await call_api("POST", RULES_URL, request)

    if result is None:
        # Never approve a claim when the rules could not be checked
        result = {"verdict": "ADJUSTER_REVIEW", "reasons": ["Rules service is not available"],
                  "rule_ids": [], "rules_version": "", "payout": "0", "retry_count": 2}

    print("[rules]", result["verdict"], result["rule_ids"])
    return {"rules": result}


async def human_review(claim):
    # Nothing may happen before interrupt(), because this runs again on resume
    answer = interrupt({"waiting_for": "decision"})
    print("[human]", answer["action"])
    return {"decision": answer}


async def comms_agent(claim):
    rules = claim["rules"]
    decision = claim.get("decision")
    if decision is None:
        decision = {"action": "approve", "payout": rules["payout"], "note": ""}

    facts = {"name": claim["policy"].get("name", "Customer")}
    if decision["action"] == "approve":
        facts["kind"] = "approved"
        facts["payout"] = decision["payout"]
    elif decision["action"] == "request_info":
        facts["kind"] = "request_info"
        facts["note"] = decision["note"] or ", ".join(claim["extracted"]["missing_documents"])
    else:
        facts["kind"] = "rejected"

    try:
        text = await llm.draft_letter(facts)
    except Exception as error:
        print("Letter AI failed:", repr(error))
        text = llm.simple_letter(facts)

    channel = claim["policy"].get("contact_channel", "email")
    # If this step runs twice after a crash, the key stops a second message
    key = f"{claim['claim_id']}:{facts['kind']}:{len(claim['messages'])}"
    await call_api("POST", NOTIFY_URL,
                   {"claim_id": claim["claim_id"], "channel": channel, "message": text, "key": key})

    return {"decision": decision, "letter": {"text": text}}


async def wait_for_documents(claim):
    """Pause until the customer's extra documents arrive, then start again."""
    answer = interrupt({"waiting_for": "documents"})

    return {
        "messages": [{"role": "user", "content": "Extra documents: " + answer["documents"]}],
        "extracted": None,
        "policy": None,
        "rules": None,
        "decision": None,
        "letter": None,
        "steps": 0,
    }
