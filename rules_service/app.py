# The rules service. Other programs send a claim here and get a verdict back.

from fastapi import FastAPI
from pydantic import BaseModel, Field

from rules_service.engine import decide

app = FastAPI(title="ClaimFlow rules service")


# What a request must look like. FastAPI rejects anything else.
class ClaimRequest(BaseModel):
    tier: str
    amount: int = Field(ge=0)
    dispute: bool
    past_claims: int = Field(ge=0)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/InsuranceClaimDecision")
def insurance_claim_decision(claim: ClaimRequest):
    return decide(claim.tier, claim.amount, claim.dispute, claim.past_claims)
