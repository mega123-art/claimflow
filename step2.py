# ClaimFlow - Step 2
# What is new compared to step 1:
#   - A "supervisor" decides which worker runs next
#   - The rules run in a separate service (rules_service folder)
#   - Postgres saves paused claims, so they survive a restart
#   - Postgres remembers each customer's past claims
#
# Run:
#   python step2.py               start a new claim
#   python step2.py resume ID     continue a paused claim
#   python step2.py reset         forget all remembered claims

import sys
import time
import uuid
from typing import TypedDict

import httpx
from dotenv import dotenv_values
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from langgraph.store.postgres import PostgresStore
from langgraph.types import Command, interrupt

# Reuse the parts from step 1
from step1 import SAMPLE_CLAIMS, ask_human, read_claim

RULES_URL = "http://localhost:8001/InsuranceClaimDecision"

# Fake customer database
CUSTOMERS = {
    "POL101": {"name": "Asha", "tier": "premium", "past_claims": 0},
    "POL102": {"name": "Ravi", "tier": "standard", "past_claims": 1},
    "POL103": {"name": "Karan", "tier": "basic", "past_claims": 4},
}


class Claim(TypedDict):
    claim_id: str
    text: str
    policy_id: str
    amount: int
    dispute: bool
    policy: dict
    verdict: str
    reasons: list
    rule_ids: list
    rules_version: str
    payout: int
    approved: bool
    human_done: bool
    letter: str


# ---------- Supervisor ----------

def supervisor(claim):
    """The supervisor changes nothing. choose_worker() picks who goes next."""
    return {}


def choose_worker(claim):
    if "policy_id" not in claim:
        return "intake_worker"
    if "policy" not in claim:
        return "policy_worker"
    if "verdict" not in claim:
        return "check_rules"
    if claim["verdict"] != "FAST_TRACK" and "human_done" not in claim:
        return "human_review"
    if "letter" not in claim:
        return "comms_worker"
    return END


# ---------- Workers ----------

def policy_worker(claim, *, store: BaseStore):
    """Find the customer and count their past claims from memory."""
    customer = CUSTOMERS.get(claim["policy_id"])

    if customer is None:
        print("[2] No such policy")
        return {"policy": {}}

    saved = store.search(("policyholders", claim["policy_id"]), limit=100)

    policy = dict(customer)
    policy["past_claims"] = customer["past_claims"] + len(saved)

    print("[2] Found policy:", policy)
    return {"policy": policy}


def check_rules(claim):
    """Ask the rules service. Try 3 times. If it fails, send to a human."""
    request = {
        "tier": claim["policy"].get("tier", "unknown"),
        "amount": claim["amount"],
        "dispute": claim["dispute"],
        "past_claims": claim["policy"].get("past_claims", 0),
    }

    for attempt in range(1, 4):
        try:
            response = httpx.post(RULES_URL, json=request, timeout=5)
            response.raise_for_status()
            result = response.json()
            print("[3] Rules say:", result["verdict"], result["rule_ids"])
            result["approved"] = result["verdict"] == "FAST_TRACK"
            return result
        except httpx.HTTPError as error:
            print("[3] Rules service failed, try", attempt, "-", error)
            if attempt < 3:
                time.sleep(attempt)

    # Never approve a claim when the rules could not be checked
    return {
        "verdict": "ADJUSTER_REVIEW",
        "reasons": ["Rules service is not available"],
        "rule_ids": [],
        "rules_version": "",
        "payout": 0,
        "approved": False,
    }


def human_review(claim):
    answer = interrupt("Waiting for the adjuster")
    print("[4] Human said:", answer)
    return {"approved": answer["approved"], "payout": answer["payout"], "human_done": True}


def comms_worker(claim, *, store: BaseStore):
    """Write the letter and remember this claim."""
    name = claim["policy"].get("name", "Customer")

    if claim["approved"]:
        letter = f"Dear {name}, your claim is approved. We will pay INR {claim['payout']}."
    else:
        letter = f"Dear {name}, sorry, your claim was not approved."

    if claim["policy"]:
        memory = {"amount": claim["amount"], "approved": claim["approved"], "payout": claim["payout"]}
        # The claim id is the key, so the same claim is never counted twice
        store.put(("policyholders", claim["policy_id"]), claim["claim_id"], memory)

    return {"letter": letter}


# ---------- Connect everything ----------

def build_app(checkpointer, store):
    graph = StateGraph(Claim)

    graph.add_node("supervisor", supervisor)
    graph.add_node("intake_worker", read_claim)
    graph.add_node("policy_worker", policy_worker)
    graph.add_node("check_rules", check_rules)
    graph.add_node("human_review", human_review)
    graph.add_node("comms_worker", comms_worker)

    workers = ["intake_worker", "policy_worker", "check_rules", "human_review", "comms_worker"]

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", choose_worker, workers + [END])

    # Every worker reports back to the supervisor
    for worker in workers:
        graph.add_edge(worker, "supervisor")

    return graph.compile(checkpointer=checkpointer, store=store)


# ---------- Run it from the terminal ----------

def finish(app, result, config):
    """If the claim paused, ask the human. Then print the letter."""
    claim_id = config["configurable"]["thread_id"]

    if "__interrupt__" in result:
        print()
        print("Claim id:", claim_id)
        print("It is saved. Press Ctrl+C to decide later, then run:")
        print("  uv run python step2.py resume", claim_id)

        try:
            answer = ask_human(result)
        except (KeyboardInterrupt, EOFError):
            print("\nStopped. The claim is still waiting.")
            return

        result = app.invoke(Command(resume=answer), config)

    print()
    print("LETTER:", result["letter"])


def new_claim(app):
    print("Pick a claim:")
    for number, text in SAMPLE_CLAIMS.items():
        print(number, "-", text)
    choice = input("Type 1, 2 or 3, or write your own claim: ").strip()
    text = SAMPLE_CLAIMS.get(choice, choice)
    print()

    claim_id = uuid.uuid4().hex[:8]
    config = {"configurable": {"thread_id": claim_id}}

    result = app.invoke({"claim_id": claim_id, "text": text}, config)
    finish(app, result, config)


def resume_claim(app, claim_id):
    config = {"configurable": {"thread_id": claim_id}}
    saved = app.get_state(config)

    if not saved.values:
        print("No claim with id", claim_id)
        return

    if not saved.next:
        print("This claim is already finished.")
        print("LETTER:", saved.values["letter"])
        return

    if saved.interrupts:
        result = dict(saved.values)
        result["__interrupt__"] = saved.interrupts
    else:
        # The program stopped in the middle, so carry on from the last saved step
        result = app.invoke(None, config)

    finish(app, result, config)


def reset_memory(store):
    for policy_id in CUSTOMERS:
        for item in store.search(("policyholders", policy_id), limit=100):
            store.delete(("policyholders", policy_id), item.key)
    print("Claim memory cleared.")


def main():
    database_url = dotenv_values(".env")["DATABASE_URL"]

    with PostgresSaver.from_conn_string(database_url) as checkpointer:
        with PostgresStore.from_conn_string(database_url) as store:
            # Creates the tables the first time
            checkpointer.setup()
            store.setup()

            app = build_app(checkpointer, store)

            if len(sys.argv) == 3 and sys.argv[1] == "resume":
                resume_claim(app, sys.argv[2])
            elif len(sys.argv) == 2 and sys.argv[1] == "reset":
                reset_memory(store)
            elif len(sys.argv) == 1:
                new_claim(app)
            else:
                print("Use: step2.py | step2.py resume ID | step2.py reset")


if __name__ == "__main__":
    main()
