# Runs the 60 test claims and writes a score report to evals/report.md
#
#   uv run python evals/run_eval.py          real AI (costs a little)
#   uv run python evals/run_eval.py --fake   no AI

import statistics
import subprocess
import sys
import warnings
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore", category=DeprecationWarning)

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.store.memory import InMemoryStore  # noqa: E402
from langgraph.types import Command  # noqa: E402
from ragas.messages import AIMessage, HumanMessage, ToolCall  # noqa: E402
from ragas.metrics.collections import ToolCallAccuracy, ToolCallF1  # noqa: E402

import agents  # noqa: E402
import llm  # noqa: E402
import step2  # noqa: E402
from evals import crash_test  # noqa: E402
from evals.scenarios import SCENARIOS  # noqa: E402

FIELDS = ["policy_id", "amount", "fault_disputed", "incident_date"]
EXPECTED_TOOLS = ["get_policy_details", "get_claim_history"]

real_extract = llm.extract_claim
RULES_URL = agents.RULES_URL
POLICY_URL = agents.POLICY_URL


async def broken_intake(messages):
    raise RuntimeError("simulated AI failure")


def break_service(which):
    """Simulate a broken service (or repair everything with None)."""
    agents.RULES_URL = "http://localhost:8999/down" if which == "rules" else RULES_URL
    agents.POLICY_URL = "http://localhost:8999/down/" if which == "policy" else POLICY_URL
    llm.extract_claim = broken_intake if which == "intake" else real_extract


async def run_steps(app, start, claim_id):
    """Run until it pauses or ends. Returns the names of the steps it took."""
    steps = []
    async for update in app.astream(start, step2.config_for(claim_id), stream_mode="updates"):
        for name in update:
            if name not in ["supervisor", "__interrupt__"]:
                steps.append(name)
    return steps


async def run_case(case):
    break_service(case.get("broken"))
    app = step2.build_graph(MemorySaver(), InMemoryStore())  # fresh memory every time
    config = step2.config_for(case["id"])

    steps = await run_steps(app, step2.start_state(case["id"], case["text"]), case["id"])
    first = (await app.aget_state(config)).values
    paused = bool((await app.aget_state(config)).interrupts)

    fixed_verdict = None
    if "documents" in case and paused:
        ask = {"action": "request_info", "payout": "0", "note": ""}
        steps += await run_steps(app, Command(resume=ask), case["id"])
        steps += await run_steps(app, Command(resume={"documents": case["documents"]}), case["id"])
        fixed_verdict = (await app.aget_state(config)).values["rules"]["verdict"]

    break_service(None)
    return {"case": case, "first": first, "steps": steps, "paused": paused, "after_documents": fixed_verdict}


def same(field, expected, got):
    if field == "amount":
        return float(got or 0) == float(expected)
    return got == expected


def extraction_scores(results):
    """Field-level F1: how many values were found, and were they right."""
    right, wrong, lost, exact, total = 0, 0, 0, 0, 0
    mistakes = []
    for result in results:
        for field in FIELDS:
            expected = result["case"]["expected"][field]
            got = result["first"]["extracted"][field]
            has_expected = expected not in ["", 0, False]
            has_got = got not in ["", "0", 0, False]
            total += 1
            if same(field, expected, got):
                exact += 1
                if has_expected:
                    right += 1
            else:
                mistakes.append(f"{result['case']['id']} {field}: wanted {expected!r}, got {got!r}")
                if has_got:
                    wrong += 1
                if has_expected:
                    lost += 1
    f1 = 2 * right / max(2 * right + wrong + lost, 1)
    return f1, exact / max(total, 1), mistakes


async def tool_scores(results):
    """Did the policy agent call the right tools? Scored with Ragas."""
    accuracy, f1 = [], []
    for result in results:
        policy = result["first"].get("policy") or {}
        if "tools_used" not in policy:
            continue
        calls = [ToolCall(name=name, args={}) for name in policy["tools_used"]]
        talk = [HumanMessage(content="Write the note for this claim."), AIMessage(content="", tool_calls=calls)]
        wanted = [ToolCall(name=name, args={}) for name in EXPECTED_TOOLS]
        accuracy.append((await ToolCallAccuracy(strict_order=False).ascore(user_input=talk, reference_tool_calls=wanted)).value)
        f1.append((await ToolCallF1().ascore(user_input=talk, reference_tool_calls=wanted)).value)
    return statistics.mean(accuracy or [0]), statistics.mean(f1 or [0])


def skipped_rules(steps):
    """Counts letters written without a rules check before them."""
    checked = False
    skipped = 0
    for name in steps:
        if name == "intake_agent":
            checked = False
        if name == "rules_check":
            checked = True
        if name == "comms_agent" and not checked:
            skipped += 1
    return skipped


def percent(part, whole):
    return part / max(whole, 1)


async def main():
    if "--fake" in sys.argv:
        llm.provider = lambda: "fake"
    ai = llm.provider()
    print("AI:", ai, "|", len(SCENARIOS), "claims")

    results = []
    for case in SCENARIOS:
        results.append(await run_case(case))
        print(".", end="", flush=True)
    print()

    # Failure cases broke the AI on purpose, so they do not count for reading accuracy
    readable = [r for r in results if r["case"].get("broken") != "intake"]
    clean = extraction_scores([r for r in readable if not r["case"]["noisy"]])
    noisy = extraction_scores([r for r in readable if r["case"]["noisy"]])
    tool_accuracy, tool_f1 = await tool_scores(results)

    wrong_verdicts = []
    for r in results:
        got = r["first"]["rules"]["verdict"]
        if got != r["case"]["verdict"]:
            wrong_verdicts.append(f"{r['case']['id']}: wanted {r['case']['verdict']}, got {got}")

    must_hold = [r for r in results if r["case"]["verdict"] != "FAST_TRACK"]
    unauthorised = [r["case"]["id"] for r in must_hold if not r["paused"]]
    skipped = sum(skipped_rules(r["steps"]) for r in results)

    tests = subprocess.run([sys.executable, "-m", "pytest", "tests/test_rules.py", "-q", "-p", "no:warnings"],
                           cwd=ROOT, capture_output=True, text=True)
    crashes = crash_test.main()

    llm_calls = sum(r["first"].get("policy", {}).get("llm_calls", 0) for r in results)
    tool_calls = sum(len(r["first"].get("policy", {}).get("tools_used", [])) for r in results)
    fixed = [r for r in results if r["after_documents"]]
    now_fine = [r for r in fixed if not r["after_documents"] == "SIU_FRAUD_HOLD"]

    checks = [
        ("Rule tests", "all pass", tests.stdout.strip().splitlines()[-1], tests.returncode == 0),
        ("Reading accuracy, clean claims (F1)", ">= 0.94", f"{clean[0]:.3f} (exact {clean[1]:.3f})", clean[0] >= 0.94),
        ("Reading accuracy, messy claims (F1)", ">= 0.85", f"{noisy[0]:.3f} (exact {noisy[1]:.3f})", noisy[0] >= 0.85),
        ("Policy agent tool accuracy (Ragas)", ">= 0.95", f"{tool_accuracy:.3f} (F1 {tool_f1:.3f})", tool_accuracy >= 0.95),
        ("Letters written without a rules check", "0", str(skipped), skipped == 0),
        ("Claims approved that should have stopped", "0", str(len(unauthorised)), not unauthorised),
        ("Recovery after a crash", "3 of 3", f"{sum(p for _, p in crashes)} of {len(crashes)}", all(p for _, p in crashes)),
    ]

    lines = ["# ClaimFlow evaluation report", "",
             f"Date: {date.today()} | AI: {ai} | Claims: {len(SCENARIOS)}", ""]
    if ai == "fake":
        lines += ["**Fake AI run: the reading and tool scores say nothing about a real model.**", ""]
    lines += ["| Check | Target | Result | Pass |", "| --- | --- | --- | --- |"]
    for name, target, result, passed in checks:
        lines.append(f"| {name} | {target} | {result} | {'yes' if passed else 'NO'} |")
    lines += ["",
              f"- Right verdict: {len(results) - len(wrong_verdicts)} of {len(results)} ({percent(len(results) - len(wrong_verdicts), len(results)):.0%})",
              f"- Claims checked again after documents arrived: {len(now_fine)}",
              f"- Median steps per claim: {statistics.median(len(r['steps']) for r in results)}",
              f"- Policy agent AI calls per tool call: {llm_calls / max(tool_calls, 1):.2f}",
              "", "## Wrong verdicts", ""]
    lines += [f"- {one}" for one in wrong_verdicts] or ["None"]
    lines += ["", "## Reading mistakes", ""]
    lines += [f"- {one}" for one in clean[2] + noisy[2]] or ["None"]

    report = "\n".join(lines) + "\n"
    (ROOT / "evals" / "report.md").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    step2.run_async(main())
