# ClaimFlow - Step 3: the web version
#   review screen, live progress, encryption, memory of similar claims
#
# Run:   uv run python step3.py
# Open:  http://localhost:8000

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

import uvicorn
from dotenv import dotenv_values
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

import llm
import memory
import step2
from secure import encrypted_serializer

# Filled in when the server starts
app_parts = {}

# Stops two clicks from deciding the same claim twice
decision_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(web):
    """Open the database when the server starts, close it when it stops."""
    step2.start_tracing()
    pool = AsyncConnectionPool(
        dotenv_values(".env")["DATABASE_URL"],
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=False,
    )
    await pool.open()

    checkpointer = AsyncPostgresSaver(pool, serde=encrypted_serializer())
    store = AsyncPostgresStore(pool, index={"dims": memory.EMBED_SIZE, "embed": memory.embed})
    await checkpointer.setup()
    await store.setup()

    app_parts["store"] = store
    app_parts["graph"] = step2.build_graph(checkpointer, store)
    print("AI:", "FAKE AI (no API key in .env)" if llm.provider() == "fake" else llm.provider())
    yield
    await pool.close()


web = FastAPI(title="ClaimFlow", lifespan=lifespan)
web.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


class NewClaim(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class Decision(BaseModel):
    action: str = Field(pattern="^(approve|reject|request_info)$")
    payout: Decimal = Field(default=0, ge=0, decimal_places=2)
    note: str = Field(default="", max_length=500)
    adjuster: str = Field(default="adjuster", max_length=60)  # no login yet


class Documents(BaseModel):
    documents: str = Field(min_length=1, max_length=2000)


async def saved_claim(claim_id):
    saved = await app_parts["graph"].aget_state(step2.config_for(claim_id))
    if not saved.values:
        raise HTTPException(404, "No such claim")
    return saved


def waiting_for(saved):
    """Returns "decision", "documents" or "" (not waiting)."""
    if saved.interrupts:
        return saved.interrupts[0].value["waiting_for"]
    return ""


async def set_status(claim_id):
    saved = await app_parts["graph"].aget_state(step2.config_for(claim_id))
    status = "done"
    if waiting_for(saved):
        status = "waiting for " + waiting_for(saved)
    elif saved.next or not saved.values.get("letter"):
        status = "failed"
    await app_parts["store"].aput(("claims",), claim_id, {"status": status, "since": time.time()}, index=False)
    return status


async def remember(claim_id):
    """Runs in the background after a claim is closed."""
    saved = await saved_claim(claim_id)
    if not saved.next and saved.values.get("letter"):
        await memory.remember_claim(app_parts["store"], saved.values)


def message(data):
    """One live update, in the format browsers understand."""
    return "data: " + json.dumps(data) + "\n\n"


async def run_claim(claim_id, text):
    yield message({"step": "started", "claim_id": claim_id})
    graph = app_parts["graph"]

    try:
        start = step2.start_state(claim_id, text)
        with step2.claim_span(claim_id):
            async for update in graph.astream(start, step2.config_for(claim_id), stream_mode="updates"):
                for step_name in update:
                    if step_name not in ["supervisor", "__interrupt__"]:
                        yield message({"step": step_name, "claim_id": claim_id})
        status = await set_status(claim_id)
    except Exception as error:
        print("Claim failed:", claim_id, repr(error))
        status = "failed"

    yield message({"step": status, "claim_id": claim_id})


@web.get("/")
async def home():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@web.post("/claims")
async def new_claim(body: NewClaim):
    claim_id = uuid.uuid4().hex[:8]
    return StreamingResponse(
        run_claim(claim_id, body.text),
        media_type="text/event-stream",
        background=BackgroundTask(remember, claim_id),
    )


@web.get("/claims")
async def list_claims():
    items = await app_parts["store"].asearch(("claims",), limit=50)
    return [{"claim_id": item.key, "status": item.value["status"]} for item in items]


@web.get("/claims/{claim_id}")
async def one_claim(claim_id: str):
    saved = await saved_claim(claim_id)
    claim = saved.values
    extracted = claim.get("extracted") or {}
    policy = claim.get("policy") or {}
    letter = claim.get("letter") or {}

    similar = []
    if extracted and policy:
        similar = await memory.similar_claims(app_parts["store"], claim)

    return {
        "claim_id": claim_id,
        "text": "\n".join(m.content for m in claim["messages"]),
        "extracted": extracted,
        "policy": policy,
        "rules": claim.get("rules") or {},
        "waiting_for": waiting_for(saved),
        "letter": letter.get("text", ""),
        "similar": similar,
    }


@web.post("/claims/{claim_id}/decision")
async def decide_claim(claim_id: str, body: Decision, background: BackgroundTasks):
    async with decision_lock:
        saved = await saved_claim(claim_id)
        if waiting_for(saved) != "decision":
            raise HTTPException(409, "This claim is not waiting for a decision")

        payout = body.payout if body.action == "approve" else 0
        if body.action == "approve" and payout == 0:
            raise HTTPException(422, "The payout must be more than 0")
        if payout > Decimal(saved.values["extracted"]["amount"]):
            raise HTTPException(422, "The payout cannot be more than the claimed amount")

        answer = {"action": body.action, "payout": str(payout), "note": body.note}
        item = await app_parts["store"].aget(("claims",), claim_id)
        with step2.claim_span(claim_id):
            # Who decided, and how long the claim was waiting
            with step2.tracer.start_as_current_span("human_review") as span:
                span.set_attribute("review.adjuster", body.adjuster)
                span.set_attribute("review.action", body.action)
                if item:
                    span.set_attribute("review.pause_seconds", time.time() - item.value.get("since", time.time()))
            await app_parts["graph"].ainvoke(Command(resume=answer), step2.config_for(claim_id))
        await set_status(claim_id)
        background.add_task(remember, claim_id)

    return await one_claim(claim_id)


@web.post("/claims/{claim_id}/documents")
async def add_documents(claim_id: str, body: Documents, background: BackgroundTasks):
    async with decision_lock:
        saved = await saved_claim(claim_id)
        if waiting_for(saved) != "documents":
            raise HTTPException(409, "This claim is not waiting for documents")

        answer = {"documents": body.documents}
        with step2.claim_span(claim_id):
            await app_parts["graph"].ainvoke(Command(resume=answer), step2.config_for(claim_id))
        await set_status(claim_id)
        background.add_task(remember, claim_id)

    return await one_claim(claim_id)


if __name__ == "__main__":
    # 127.0.0.1 = only this computer can open it (there is no login yet)
    server = uvicorn.Server(uvicorn.Config(web, host="127.0.0.1", port=8000))
    step2.run_async(server.serve())
