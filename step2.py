# ClaimFlow - Step 2: the core system
#   supervisor + 3 AI workers + rules service + Postgres
#
# Run:
#   uv run python step2.py               start a new claim
#   uv run python step2.py resume ID     continue a paused claim

import asyncio
import functools
import selectors
import sys
import uuid
from decimal import Decimal
from typing import Annotated, TypedDict

from dotenv import dotenv_values
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.types import Command
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

import agents
import llm
import memory
from rules_service.tracing import setup_tracing
from secure import encrypted_serializer
from step1 import SAMPLE_CLAIMS


# The data that moves between the steps.
# Personal data is kept in dicts and lists, because those get encrypted.
class Claim(TypedDict):
    claim_id: str
    steps: int
    messages: Annotated[list, add_messages]  # new messages are added to the list
    extracted: dict
    policy: dict
    rules: dict
    decision: dict
    letter: dict


tracer = trace.get_tracer("claimflow")


def start_tracing():
    if setup_tracing("claimflow-agents"):
        # Adds the trace id to calls to the other services
        HTTPXClientInstrumentor().instrument()


def claim_span(claim_id):
    """The top entry of a trace. All steps of one run are listed under it."""
    return tracer.start_as_current_span("invoke_agent ClaimFlow", attributes={
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": "ClaimFlow",
        "langfuse.session.id": claim_id,  # groups all runs of one claim
    })


def traced(name, worker):
    """Wrap a worker so that it shows up in the trace."""
    @functools.wraps(worker)
    async def run(*args, **kwargs):
        with tracer.start_as_current_span(name):
            return await worker(*args, **kwargs)
    return run


def build_graph(checkpointer, store):
    graph = StateGraph(Claim)

    graph.add_node("supervisor", agents.supervisor)
    graph.add_node("intake_agent", traced("intake_agent", agents.intake_agent))
    graph.add_node("policy_agent", traced("policy_agent", agents.policy_agent))
    graph.add_node("rules_check", traced("rules_check", agents.rules_check))
    graph.add_node("human_review", agents.human_review)
    graph.add_node("comms_agent", traced("comms_agent", agents.comms_agent))
    graph.add_node("wait_for_documents", agents.wait_for_documents)

    workers = ["intake_agent", "policy_agent", "rules_check", "human_review",
               "comms_agent", "wait_for_documents"]

    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", agents.choose_worker, workers + [END])

    # Every worker reports back to the supervisor
    for worker in workers:
        graph.add_edge(worker, "supervisor")

    return graph.compile(checkpointer=checkpointer, store=store)


def config_for(claim_id):
    return {"configurable": {"thread_id": claim_id}, "recursion_limit": 100}


def start_state(claim_id, text):
    return {"claim_id": claim_id, "messages": [{"role": "user", "content": text}]}


def run_async(main_function):
    """Run async code. On Windows, Postgres needs this kind of event loop."""
    return asyncio.run(main_function, loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


# ---------- Terminal ----------

def ask_decision(claim):
    print()
    print("--- PAUSED: a human must decide ---")
    print("Verdict:", claim["rules"]["verdict"])
    print("Reasons:", claim["rules"]["reasons"])
    print("Note:", claim["policy"].get("note", ""))
    print("Suggested payout: INR", claim["rules"]["payout"])

    choice = ""
    while choice not in ["a", "r", "m"]:
        choice = input("a = approve, r = reject, m = ask for more documents: ").strip().lower()

    if choice == "r":
        return {"action": "reject", "payout": "0", "note": ""}
    if choice == "m":
        return {"action": "request_info", "payout": "0", "note": input("What is needed? ").strip()}

    claimed = Decimal(claim["extracted"]["amount"])
    while True:
        payout = input("Payout (press Enter for the suggested one): ").strip() or claim["rules"]["payout"]
        if payout.replace(".", "", 1).isdigit() and 0 < Decimal(payout) <= claimed:
            return {"action": "approve", "payout": payout, "note": ""}
        print("Type a number above 0, not more than the claimed amount.")


async def run_until_done(app, store, claim_id, start):
    """Run the claim, asking the human whenever it pauses."""
    config = config_for(claim_id)
    if start is not None:
        with claim_span(claim_id):
            await app.ainvoke(start, config)

    while True:
        saved = await app.aget_state(config)
        claim = saved.values

        if saved.interrupts:
            if saved.interrupts[0].value["waiting_for"] == "documents":
                print("\nLETTER:", claim["letter"]["text"])
                print("Waiting for documents. Claim id:", claim_id)
                documents = input("Type what the customer sent (or press Enter to stop): ").strip()
                if not documents:
                    return
                await app.ainvoke(Command(resume={"documents": documents}), config)
            else:
                print("\nClaim id:", claim_id)
                await app.ainvoke(Command(resume=ask_decision(claim)), config)
        elif saved.next:
            # The program stopped in the middle, so carry on
            await app.ainvoke(None, config)
        else:
            print("\nLETTER:", claim["letter"]["text"])
            await memory.remember_claim(store, claim)
            return


async def main():
    start_tracing()
    print("AI:", "FAKE AI (no API key in .env)" if llm.provider() == "fake" else llm.provider())
    database_url = dotenv_values(".env")["DATABASE_URL"]
    index = {"dims": memory.EMBED_SIZE, "embed": memory.embed}

    async with AsyncPostgresSaver.from_conn_string(database_url, serde=encrypted_serializer()) as checkpointer:
        async with AsyncPostgresStore.from_conn_string(database_url, index=index) as store:
            await checkpointer.setup()
            await store.setup()
            app = build_graph(checkpointer, store)

            if len(sys.argv) == 3 and sys.argv[1] == "resume":
                claim_id = sys.argv[2]
                if not (await app.aget_state(config_for(claim_id))).values:
                    print("No claim with id", claim_id)
                    return
                await run_until_done(app, store, claim_id, None)
                return

            for number, text in SAMPLE_CLAIMS.items():
                print(number, "-", text)
            choice = input("Type 1, 2 or 3, or write your own claim: ").strip()
            claim_id = uuid.uuid4().hex[:8]
            await run_until_done(app, store, claim_id, start_state(claim_id, SAMPLE_CLAIMS.get(choice, choice)))


if __name__ == "__main__":
    try:
        run_async(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. A paused claim stays saved: use  step2.py resume ID")
