# Stand-ins for the company's own systems:
#   - the policy database (read only)
#   - the email / notification service

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Mock company APIs")

# past_claims = claims in the last 12 months
POLICIES = {
    "POL101": {"name": "Asha", "tier": "premium", "coverage_limit": 300000, "region": "west", "past_claims": 0, "contact_channel": "email"},
    "POL102": {"name": "Ravi", "tier": "standard", "coverage_limit": 200000, "region": "west", "past_claims": 1, "contact_channel": "sms"},
    "POL103": {"name": "Karan", "tier": "basic", "coverage_limit": 100000, "region": "north", "past_claims": 4, "contact_channel": "email"},
}

# Messages "sent" so far, so we can look at them
SENT = []


class Notification(BaseModel):
    claim_id: str
    channel: str
    message: str
    key: str  # the same key is only sent once


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/policies/{policy_id}")
def get_policy(policy_id: str):
    if policy_id not in POLICIES:
        raise HTTPException(404, "No such policy")
    return POLICIES[policy_id]


@app.post("/notify")
def notify(body: Notification):
    for old in SENT:
        if old["key"] == body.key:
            return {"sent": False, "duplicate": True}
    SENT.append(body.model_dump())
    print("NOTIFY", body.channel, body.claim_id)
    return {"sent": True}


@app.get("/notifications")
def notifications():
    return SENT
