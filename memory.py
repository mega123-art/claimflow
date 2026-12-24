# Long-term memory, kept in the Postgres Store. Two kinds:
#   1. Profile: one small record per customer, read directly by key
#   2. Episodes: summaries of finished claims, searched by meaning

import asyncio
from datetime import date, timedelta

from llm import summarise

# The free embedding model that runs on this computer
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
EMBED_SIZE = 384

# Only show old claims at least this similar (1.0 means the same)
MIN_SCORE = 0.72

model = None

# Stops two background saves from overwriting each other's profile changes
profile_lock = asyncio.Lock()


def embed(texts):
    """Turn texts into numbers that capture their meaning."""
    global model
    if model is None:
        from fastembed import TextEmbedding
        model = TextEmbedding(EMBED_MODEL)

    return [vector.tolist() for vector in model.embed(list(texts))]


def empty_profile():
    return {"claims": {}, "open_dispute_ids": [], "contact_channel": "", "tier": ""}


async def get_profile(store, policy_id):
    item = await store.aget(("policyholders", policy_id), "profile")
    profile = empty_profile()
    if item is not None:
        profile.update(item.value)
    return profile


def claims_last_year(profile, this_claim_id):
    """Ids of this customer's other claims from the last 12 months."""
    oldest = (date.today() - timedelta(days=365)).isoformat()
    found = []
    for claim_id, day in profile["claims"].items():
        if claim_id != this_claim_id and day >= oldest:
            found.append(claim_id)
    return found


async def set_dispute(store, policy_id, claim_id, is_open):
    async with profile_lock:
        profile = await get_profile(store, policy_id)
        ids = [one for one in profile["open_dispute_ids"] if one != claim_id]
        if is_open:
            ids.append(claim_id)
        profile["open_dispute_ids"] = ids
        await store.aput(("policyholders", policy_id), "profile", profile, index=False)


async def remember_claim(store, claim):
    """Runs after a claim is closed. Saving the same claim twice changes nothing."""
    claim_id = claim["claim_id"]
    policy = claim["policy"]
    if not policy.get("name"):
        return

    policy_id = claim["extracted"]["policy_id"]
    async with profile_lock:
        profile = await get_profile(store, policy_id)
        profile["claims"].setdefault(claim_id, date.today().isoformat())
        profile["open_dispute_ids"] = [one for one in profile["open_dispute_ids"] if one != claim_id]
        profile["contact_channel"] = policy["contact_channel"]
        profile["tier"] = policy["tier"]
        await store.aput(("policyholders", policy_id), "profile", profile, index=False)

    summary = await summarise(claim["extracted"]["incident"])
    if summary:
        episode = {
            "summary": summary,
            "verdict": claim["rules"]["verdict"],
            "approved": claim["decision"]["action"] == "approve",
            "payout": claim["decision"]["payout"],
        }
        await store.aput(("claim_episodes", policy["region"]), claim_id, episode, index=["summary"])


async def similar_claims(store, claim):
    region = claim["policy"].get("region")
    incident = claim["extracted"]["incident"]
    if not region or not incident:
        return []

    found = []
    for item in await store.asearch(("claim_episodes", region), query=incident, limit=5):
        # The store has no built-in cut-off, so we filter by score ourselves
        if item.key != claim["claim_id"] and item.score is not None and item.score >= MIN_SCORE:
            row = dict(item.value)
            row["claim_id"] = item.key
            row["score"] = round(item.score, 2)
            found.append(row)
    return found
