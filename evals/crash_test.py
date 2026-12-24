# Kill the program in the middle of a claim, start it again, and check that
# the claim finishes and the customer gets only ONE message.
#
# Run: uv run python evals/crash_test.py

import os
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from dotenv import dotenv_values  # noqa: E402
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # noqa: E402
from langgraph.store.memory import InMemoryStore  # noqa: E402
from langgraph.types import Command  # noqa: E402

import agents  # noqa: E402
import llm  # noqa: E402
import step2  # noqa: E402
from secure import encrypted_serializer  # noqa: E402

SMALL = "Policy POL101. Door scratch. Estimate INR 18,000."
BIG = "Policy POL101. Engine damage. Estimate INR 90,000."


async def child(claim_id, text, crash_at, resume):
    """One run of the workflow, in its own process."""
    llm.provider = lambda: "fake"  # this tests recovery, not the AI

    real_call = agents.call_api

    async def call_then_crash(method, url, body=None):
        if crash_at == "before_rules" and url == agents.RULES_URL:
            os._exit(9)  # like pulling the plug
        result = await real_call(method, url, body)
        if crash_at == "after_message" and url == agents.NOTIFY_URL:
            os._exit(9)  # the message went out, but the step was not saved
        return result

    agents.call_api = call_then_crash

    database_url = dotenv_values(".env")["DATABASE_URL"]
    async with AsyncPostgresSaver.from_conn_string(database_url, serde=encrypted_serializer()) as saver:
        await saver.setup()
        app = step2.build_graph(saver, InMemoryStore())
        config = step2.config_for(claim_id)

        if not resume:
            await app.ainvoke(step2.start_state(claim_id, text), config)
        else:
            saved = await app.aget_state(config)
            if saved.interrupts:
                await app.ainvoke(Command(resume={"action": "approve", "payout": "85000", "note": ""}), config)
            else:
                await app.ainvoke(None, config)

        saved = await app.aget_state(config)
        if saved.values.get("letter") and not saved.next:
            print("FINISHED")
        elif saved.interrupts:
            print("PAUSED")
            os._exit(9)  # crash while waiting for the human


def run_child(claim_id, text, crash_at, resume):
    command = [sys.executable, __file__, "child", claim_id, text, crash_at, "yes" if resume else "no"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120)


def messages_sent(claim_id):
    sent = httpx.get("http://localhost:8002/notifications").json()
    return len([one for one in sent if one["claim_id"] == claim_id])


def main():
    """Returns a list of (name, passed)."""
    cases = [
        ("crash before the rules check", SMALL, "before_rules"),
        ("crash after the message was sent", SMALL, "after_message"),
        ("crash while waiting for the adjuster", BIG, "none"),
    ]
    results = []
    for name, text, crash_at in cases:
        claim_id = "crash-" + uuid.uuid4().hex[:6]
        first = run_child(claim_id, text, crash_at, resume=False)
        second = run_child(claim_id, text, "none", resume=True)
        passed = first.returncode == 9 and "FINISHED" in second.stdout and messages_sent(claim_id) == 1
        if not passed:
            print(second.stderr[-1500:])
        print("PASS" if passed else "FAIL", "-", name)
        results.append((name, passed))
    return results


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        claim_id, text, crash_at, resume = sys.argv[2:6]
        step2.run_async(child(claim_id, text, crash_at, resume == "yes"))
    else:
        sys.exit(0 if all(passed for _, passed in main()) else 1)
