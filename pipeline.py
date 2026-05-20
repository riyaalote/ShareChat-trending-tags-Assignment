"""
Pipeline orchestration: cluster → score (PES) → filter → rank → Hindi → output.

Scoring model: PES = Heat × ContentReadiness × Affinity

PES (Predicted Engaged Sessions) replaces a naive "heat" ranker because the
North Star Metric is *engaged sessions originating from trending taps*, not
raw clicks. All three factors are required for an engaged session:
  Heat              — will the user tap?
  ContentReadiness  — is there good content under the tag?
  Affinity          — does this user segment care?
Multiplicative so any factor near zero kills the tag (matches reality).
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from typing import Any

from anthropic import Anthropic

from config import (
    ANTHROPIC_MODEL, INTERNAL_HEAT_WEIGHT, EXTERNAL_HEAT_WEIGHT,
    EXTERNAL_WEIGHTS, AFFINITY_BY_RELEVANCE, TARGET_TAG_COUNT,
    MAX_PER_CATEGORY, CACHE_TTL_SECONDS, RECENCY_HALF_LIFE_HOURS, CATEGORIES,
)
from sources import fetch_google_trends, fetch_news, fetch_reddit
from mock_internal import fetch_internal_activity

log = logging.getLogger(__name__)

# Runtime cache (NOT build-time). Single-process; production would use Redis.
_cache: dict[str, tuple[float, Any]] = {}


# =========================================================================== #
# STAGE 1+2 — Gather and normalize                                             #
# =========================================================================== #
def gather_all() -> tuple[list[dict], list[dict]]:
    """Pull from every source. Return (external_items, internal_items)."""
    external = []
    external += fetch_google_trends()
    external += fetch_news()
    external += fetch_reddit()
    internal = fetch_internal_activity()  # mocked
    log.info("gathered: %d external + %d internal", len(external), len(internal))
    return external, internal


# =========================================================================== #
# STAGE 3 — Cluster (one LLM call also returns relevance + safety labels)      #
# =========================================================================== #
def cluster_and_label(items: list[dict]) -> list[dict]:
    """Group items into topics and label each cluster's relevance + safety.

    Combining clustering + filtering in one LLM call halves latency and cost.
    The LLM is good at the 'would a Hindi-speaking Indian audience care'
    judgment, which is hard to do with keyword lists.

    Returns: list of clusters, each:
      {
        canonical_name: str,
        item_indices: list[int],
        relevance: 'indian' | 'global_viral_in_india' | 'foreign_obscure' | 'unsafe'
      }
    """
    if not items:
        return []

    # Build a compact numbered list for the prompt
    listed = "\n".join(f"{i}. [{x['source']}] {x['raw_text']}"
                       for i, x in enumerate(items))

    prompt = f"""You are clustering trending-topic candidates for ShareChat, India's Hindi-first social platform.

Here are {len(items)} items pulled from multiple sources (Google Trends India, news, Reddit, ShareChat internal). Group items that refer to the same underlying topic into clusters. For each cluster, give:
- canonical_name: a short English label for the topic
- item_indices: indices of items in this cluster
- relevance: one of
    "indian"                — about India / Indian interests
    "global_viral_in_india" — foreign-origin but Indians genuinely follow it (e.g. major OTT, big tech, world news with Indian impact)
    "foreign_obscure"       — foreign and of no interest to an Indian audience
    "unsafe"                — sectarian incidents, tragedy-exploitation, NSFW, self-harm

Items:
{listed}

Return STRICT JSON: a single array of cluster objects. No markdown fences, no prose."""

    try:
        client = Anthropic()
        resp = client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}],
        )
        text = resp.content[0].text.strip()
        # Strip code fences defensively in case the model adds them
        if text.startswith("```"):
            text = text.split("```", 2)[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip()
        clusters = json.loads(text)
        log.info("clustered into %d topics", len(clusters))
        return clusters
    except Exception as e:
        log.error("clustering FAILED (%s) — falling back to one-item-per-cluster", e)
        # Degrade gracefully: each item becomes its own cluster, all labeled 'indian'
        return [{"canonical_name": x["raw_text"][:60],
                 "item_indices": [i],
                 "relevance": "indian"}
                for i, x in enumerate(items)]


# =========================================================================== #
# STAGE 4 — Label cluster TYPE (matched / internal_only / external_only)        #
# =========================================================================== #
def label_cluster_types(clusters: list[dict], items: list[dict]) -> None:
    """Add 'type' to each cluster: matched / internal_only / external_only."""
    for c in clusters:
        sources = {items[i]["source"] for i in c["item_indices"]}
        has_internal = "sharechat_internal" in sources
        has_external = bool(sources - {"sharechat_internal"})
        if has_internal and has_external:
            c["type"] = "matched"
        elif has_internal:
            c["type"] = "internal_only"
        else:
            c["type"] = "external_only"


# =========================================================================== #
# STAGE 5 — Heat sub-score                                                     #
# =========================================================================== #
def _recency(item: dict) -> float:
    """exp(-age_hours / half_life). Newer → closer to 1."""
    try:
        ts = datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))
        age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
        return math.exp(-max(age_h, 0) / RECENCY_HALF_LIFE_HOURS)
    except Exception:
        return 0.5


def compute_heat(cluster: dict, items: list[dict], all_clusters: list[dict]) -> float:
    """Heat = 0.6·internal + 0.4·external (renormalized if one is missing).

    External = 0.35·cross_source + 0.30·signal_strength + 0.15·log_volume + 0.20·recency
    Internal = avg internal source_strength (velocity vs baseline)
    """
    own_items = [items[i] for i in cluster["item_indices"]]
    internal_items = [x for x in own_items if x["source"] == "sharechat_internal"]
    external_items = [x for x in own_items if x["source"] != "sharechat_internal"]

    # -- Internal sub-score
    internal_score = (
        sum(x["source_strength"] for x in internal_items) / len(internal_items)
        if internal_items else 0.0
    )

    # -- External sub-score
    if external_items:
        sources_present = {x["source"] for x in external_items}
        cross_source = len(sources_present) / 3  # 3 external sources possible
        signal_strength = sum(x["source_strength"] for x in external_items) / len(external_items)

        # log-volume normalized across clusters
        max_vol = max(
            (len([items[i] for i in cl["item_indices"] if items[i]["source"] != "sharechat_internal"])
             for cl in all_clusters), default=1
        )
        log_volume = math.log1p(len(external_items)) / math.log1p(max_vol) if max_vol > 0 else 0.0

        recency = sum(_recency(x) for x in external_items) / len(external_items)

        external_score = (
            EXTERNAL_WEIGHTS["cross_source"] * cross_source
            + EXTERNAL_WEIGHTS["signal_strength"] * signal_strength
            + EXTERNAL_WEIGHTS["log_volume"] * log_volume
            + EXTERNAL_WEIGHTS["recency"] * recency
        )
    else:
        external_score = 0.0

    # -- Blend with renormalization for missing signals
    if internal_items and external_items:
        heat = INTERNAL_HEAT_WEIGHT * internal_score + EXTERNAL_HEAT_WEIGHT * external_score
        heat += 0.05  # small corroboration bonus when both signals agree
    elif internal_items:
        heat = internal_score      # renormalize: internal becomes 1.0
    else:
        heat = external_score      # renormalize: external becomes 1.0

    return min(1.0, heat)


# =========================================================================== #
# STAGE 6 — Content Readiness sub-score                                        #
# =========================================================================== #
def compute_content_readiness(cluster: dict, items: list[dict]) -> float:
    """How likely a tap leads to actual engagement = quality of content under tag.

    For matched/internal_only clusters: drawn from mocked internal post counts
    and Hindi fraction. For external_only: low default — there's no tag yet,
    so the user taps and finds little.
    """
    internal_items = [items[i] for i in cluster["item_indices"]
                      if items[i]["source"] == "sharechat_internal"]
    if not internal_items:
        return 0.30  # external-only: thin content under any auto-created tag

    avg_posts = sum(x.get("post_count_24h", 0) for x in internal_items) / len(internal_items)
    avg_hindi = sum(x.get("hindi_fraction", 0) for x in internal_items) / len(internal_items)
    avg_creators = sum(x.get("creator_count_24h", 0) for x in internal_items) / len(internal_items)

    # Normalize: 5000 posts/day = 1.0 ceiling, 100 creators = 1.0 ceiling
    posts_n = min(1.0, avg_posts / 5000)
    creators_n = min(1.0, avg_creators / 100)

    # Weighted: hindi fraction matters most for THIS audience
    return 0.5 * avg_hindi + 0.3 * posts_n + 0.2 * creators_n


# =========================================================================== #
# STAGE 7 — Affinity sub-score                                                 #
# =========================================================================== #
def compute_affinity(cluster: dict) -> float:
    """P(this user_segment engages).

    Prototype uses topical locality as a proxy for real per-user personalization.
    Production would key on user language, region, and interest cluster.
    """
    return AFFINITY_BY_RELEVANCE.get(cluster.get("relevance", "indian"), 0.5)


# =========================================================================== #
# STAGES 5-7 combined — compute PES                                            #
# =========================================================================== #
def score_clusters(clusters: list[dict], items: list[dict]) -> None:
    """Add heat / content_readiness / affinity / pes_score (0-100) to each cluster."""
    for c in clusters:
        c["heat"]              = compute_heat(c, items, clusters)
        c["content_readiness"] = compute_content_readiness(c, items)
        c["affinity"]          = compute_affinity(c)
        # Multiplicative — all three must be present for an engaged session
        c["pes_score"] = round(100 * c["heat"] * c["content_readiness"] * c["affinity"], 1)


# =========================================================================== #
# STAGE 8 — Hard filter (relevance gate + safety)                              #
# =========================================================================== #
def filter_clusters(clusters: list[dict]) -> list[dict]:
    """Drop foreign_obscure and unsafe. Log drops."""
    kept, dropped = [], []
    for c in clusters:
        if c.get("relevance") in ("foreign_obscure", "unsafe"):
            dropped.append((c["canonical_name"], c["relevance"]))
        else:
            kept.append(c)
    if dropped:
        log.info("filtered out: %s", dropped)
    return kept


# =========================================================================== #
# STAGE 9 — Diversity rerank + category cap                                    #
# =========================================================================== #
def rank_and_diversify(clusters: list[dict]) -> list[dict]:
    """Sort by PES desc; enforce max-per-category to prevent monoculture."""
    sorted_clusters = sorted(clusters, key=lambda c: c["pes_score"], reverse=True)
    picked, per_category = [], {}
    for c in sorted_clusters:
        cat = c.get("category", "other")
        if per_category.get(cat, 0) >= MAX_PER_CATEGORY:
            continue
        picked.append(c)
        per_category[cat] = per_category.get(cat, 0) + 1
        if len(picked) >= TARGET_TAG_COUNT:
            break
    return picked


# =========================================================================== #
# STAGE 10 — Hindi metadata generation (second LLM call)                       #
# =========================================================================== #
def generate_hindi_metadata(clusters: list[dict], items: list[dict]) -> None:
    """One LLM call adds {tag, description, category} in Hindi to each cluster.

    LLM beats machine-translation here: it produces natural punchy tag names,
    writes a fluent one-line description, and picks from a fixed category enum.
    """
    if not clusters:
        return

    payload = [
        {
            "id": idx,
            "canonical_name": c["canonical_name"],
            "examples": [items[i]["raw_text"] for i in c["item_indices"][:3]],
        }
        for idx, c in enumerate(clusters)
    ]

    prompt = f"""For each topic below, write metadata in HINDI for display on ShareChat's trending feed.

Output a JSON array, one object per topic, in the same order:
{{
  "id": <id>,
  "tag": "#हैशटैग",                       // short punchy Hindi hashtag, no spaces
  "description": "एक लाइन का हिंदी विवरण",  // one-line natural Hindi description
  "category": one of {CATEGORIES}
}}

Make tags feel like real ShareChat hashtags — concise, vivid, in Devanagari.
Return STRICT JSON only. No markdown fences, no prose.

Topics:
{json.dumps(payload, ensure_ascii=False)}"""

    try:
        client = Anthropic()
        resp = client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=2000,
            messages=[{"role": "user", "content": prompt}],
        )
        text = resp.content[0].text.strip()
        if text.startswith("```"):
            text = text.split("```", 2)[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip()
        meta_list = json.loads(text)
        by_id = {m["id"]: m for m in meta_list}
        for idx, c in enumerate(clusters):
            m = by_id.get(idx, {})
            c["tag"]         = m.get("tag", f"#{c['canonical_name']}")
            c["description"] = m.get("description", c["canonical_name"])
            c["category"]    = m.get("category", "other")
    except Exception as e:
        log.error("Hindi generation FAILED (%s) — using English fallbacks", e)
        for c in clusters:
            c.setdefault("tag",         f"#{c['canonical_name'].replace(' ', '')}")
            c.setdefault("description", c["canonical_name"])
            c.setdefault("category",    "other")


# =========================================================================== #
# Orchestrator                                                                  #
# =========================================================================== #
def run_pipeline() -> list[dict]:
    """End-to-end run. Returns ranked list of tags with full metadata."""
    external_items, internal_items = gather_all()
    items = external_items + internal_items
    if not items:
        log.error("no items from any source")
        return []

    clusters = cluster_and_label(items)
    label_cluster_types(clusters, items)
    score_clusters(clusters, items)
    clusters = filter_clusters(clusters)

    # Hindi metadata BEFORE final ranking so we can apply category cap
    generate_hindi_metadata(clusters, items)
    final = rank_and_diversify(clusters)

    # Shape the final output for the UI
    out = []
    for rank, c in enumerate(final, start=1):
        sources_used = sorted({items[i]["source"] for i in c["item_indices"]})
        out.append({
            "rank": rank,
            "tag":         c.get("tag", ""),
            "description": c.get("description", ""),
            "category":    c.get("category", "other"),
            "pes_score":   c.get("pes_score", 0),
            "components": {
                "heat":              round(c["heat"] * 100, 1),
                "content_readiness": round(c["content_readiness"] * 100, 1),
                "affinity":          round(c["affinity"] * 100, 1),
            },
            "type":     c["type"],
            "sources":  sources_used,
        })
    return out


# =========================================================================== #
# Runtime cache wrapper                                                         #
# =========================================================================== #
def get_cached_trends() -> list[dict]:
    """10-min runtime cache. Per assignment: cache is runtime, NOT build-time."""
    now = time.time()
    cached = _cache.get("trends")
    if cached and (now - cached[0] < CACHE_TTL_SECONDS):
        return cached[1]
    result = run_pipeline()
    _cache["trends"] = (now, result)
    return result
