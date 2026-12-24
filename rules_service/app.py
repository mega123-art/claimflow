# The rules service. Other programs send a claim here and get a verdict back.

from decimal import Decimal

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import BaseModel, Field

from rules_service.engine import decide
from rules_service.tracing import setup_tracing

app = FastAPI(title="ClaimFlow rules service")

setup_tracing("claimflow-rules")
# Continues the trace that started in the workflow (health checks are skipped)
FastAPIInstrumentor.instrument_app(app, excluded_urls="health")
tracer = trace.get_tracer("claimflow.rules")


# What a request must look like. FastAPI rejects anything else.
class ClaimRequest(BaseModel):
    tier: str
    amount: Decimal = Field(ge=0)
    dispute: bool
    past_claims: int = Field(ge=0)
    missing_documents: int = Field(default=0, ge=0)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/InsuranceClaimDecision")
def insurance_claim_decision(claim: ClaimRequest):
    with tracer.start_as_current_span("rules.evaluate") as span:
        result = decide(claim.tier, claim.amount, claim.dispute, claim.past_claims, claim.missing_documents)
        span.set_attribute("rules.version", result["rules_version"])
        span.set_attribute("rules.hit_policy", "coverage: unique, escalation: collect")
        span.set_attribute("rules.matched_ids", result["rule_ids"])
        span.set_attribute("rules.verdict", result["verdict"])
    return result
