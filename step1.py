# ClaimFlow - Step 1
# A claim goes through these steps:
#   read claim -> find policy -> check rules -> (human review if needed) -> write letter
# There is no real AI here yet. The "AI" and the database are fake for now.

import uuid
from typing import TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt


# Claims above this amount always need a human
AUTO_APPROVE_LIMIT = 50000

# Fake policy database
POLICIES = {
    "POL101": {"name": "Asha", "limit": 300000, "deductible": 5000, "past_claims": 0},
    "POL102": {"name": "Ravi", "limit": 200000, "deductible": 10000, "past_claims": 1},
    "POL103": {"name": "Karan", "limit": 100000, "deductible": 5000, "past_claims": 4},
}

SAMPLE_CLAIMS = {
    "1": "Policy POL101. Small scratch on the door while parking. Estimate INR 18,000.",
    "2": "Policy POL102. Rear-ended in Pune, bumper damaged. Estimate INR 185,000. Third party disputed fault.",
    "3": "Policy POL103. Broken headlight. Estimate INR 20,000.",
}


# This is the data that moves from one step to the next
class Claim(TypedDict):
    text: str
    policy_id: str
    amount: int
    dispute: bool
    policy: dict
    verdict: str
    reasons: list
    payout: int
    approved: bool
    letter: str


# ---------- The steps ----------

def read_claim(claim):
    """Get the policy number, amount and dispute from the text. (Fake AI)"""
    policy_id = ""
    amount = 0

    words = claim["text"].split()
    for i in range(len(words)):
        word = words[i].strip(".,;").upper()

        # A policy number is POL and then digits, like POL101
        if word.startswith("POL") and word[3:].isdigit():
            policy_id = word

        # The amount is the word after INR
        if word == "INR" and i + 1 < len(words):
            number = words[i + 1].replace(",", "").strip(".;")
            if number.isdigit():
                amount = int(number)

    dispute = "dispute" in claim["text"].lower()

    print("[1] Read claim:", policy_id, "| INR", amount, "| dispute:", dispute)
    return {"policy_id": policy_id, "amount": amount, "dispute": dispute}


def find_policy(claim):
    """Look up the customer's policy."""
    policy = POLICIES.get(claim["policy_id"], {})
    print("[2] Found policy:", policy)
    return {"policy": policy}


def check_rules(claim):
    """Decide with plain rules. The AI never makes this decision."""
    policy = claim["policy"]
    amount = claim["amount"]
    reasons = []
    payout = 0

    if not policy:
        reasons.append("Policy not found")
    if amount == 0:
        reasons.append("Amount is missing")
    if amount > AUTO_APPROVE_LIMIT:
        reasons.append("Amount is above the auto-approve limit")
    if claim["dispute"]:
        reasons.append("Fault is disputed")

    if policy and amount > 0:
        # Pay up to the policy limit, minus the customer's own share
        payout = min(amount, policy["limit"]) - policy["deductible"]
        if payout <= 0:
            payout = 0
            reasons.append("Nothing to pay after the deductible")

    if policy and policy["past_claims"] > 2:
        verdict = "SIU_FRAUD_HOLD"
        reasons.append("More than 2 past claims")
    elif reasons:
        verdict = "ADJUSTER_REVIEW"
    else:
        verdict = "FAST_TRACK"
        reasons.append("All checks passed")

    print("[3] Rules say:", verdict, reasons)
    return {
        "verdict": verdict,
        "reasons": reasons,
        "payout": payout,
        "approved": verdict == "FAST_TRACK",
    }


def human_review(claim):
    """Pause here and wait for a human."""
    # interrupt() stops the workflow. When we resume, the human's answer comes back here.
    answer = interrupt("Waiting for the adjuster")
    print("[4] Human said:", answer)
    return {"approved": answer["approved"], "payout": answer["payout"]}


def write_letter(claim):
    """Write the message to the customer. (Fake AI)"""
    name = claim["policy"].get("name", "Customer")

    if claim["approved"]:
        letter = f"Dear {name}, your claim is approved. We will pay INR {claim['payout']}."
    else:
        letter = f"Dear {name}, sorry, your claim was not approved."

    return {"letter": letter}


def where_next(claim):
    """After the rules: go to the letter, or to a human first."""
    if claim["verdict"] == "FAST_TRACK":
        return "write_letter"
    return "human_review"


# ---------- Connect the steps ----------

def build_app():
    graph = StateGraph(Claim)

    graph.add_node("read_claim", read_claim)
    graph.add_node("find_policy", find_policy)
    graph.add_node("check_rules", check_rules)
    graph.add_node("human_review", human_review)
    graph.add_node("write_letter", write_letter)

    graph.add_edge(START, "read_claim")
    graph.add_edge("read_claim", "find_policy")
    graph.add_edge("find_policy", "check_rules")
    graph.add_conditional_edges("check_rules", where_next, ["write_letter", "human_review"])
    graph.add_edge("human_review", "write_letter")
    graph.add_edge("write_letter", END)

    # MemorySaver remembers a paused claim (only while the program is running)
    return graph.compile(checkpointer=MemorySaver())


# ---------- Run it from the terminal ----------

def ask_human(claim):
    """Ask the adjuster to approve or reject."""
    print()
    print("--- PAUSED: a human must decide ---")
    print("Reasons:", claim["reasons"])
    print("Suggested payout: INR", claim["payout"])

    choice = ""
    while choice not in ["a", "r"]:
        choice = input("Type a to approve or r to reject: ").strip().lower()

    if choice == "r":
        return {"approved": False, "payout": 0}

    while True:
        new_amount = input("Payout amount (press Enter to keep the suggested one): ").strip()
        if new_amount == "":
            payout = claim["payout"]
        elif new_amount.isdigit():
            payout = int(new_amount)
        else:
            print("Please type numbers only.")
            continue

        if payout > 0:
            return {"approved": True, "payout": payout}
        print("The payout must be more than 0.")


def main():
    app = build_app()

    print("Pick a claim:")
    for number in SAMPLE_CLAIMS:
        print(number, "-", SAMPLE_CLAIMS[number])
    choice = input("Type 1, 2 or 3, or write your own claim: ").strip()
    text = SAMPLE_CLAIMS.get(choice, choice)
    print()

    # Each claim gets its own id, so the app knows which claim to resume
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    result = app.invoke({"text": text}, config)

    # If the workflow paused, ask the human and then continue
    if "__interrupt__" in result:
        answer = ask_human(result)
        result = app.invoke(Command(resume=answer), config)

    print()
    print("LETTER:", result["letter"])


if __name__ == "__main__":
    main()
