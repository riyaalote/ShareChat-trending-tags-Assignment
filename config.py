"""
Configuration — all tunable parameters live here.

Weights below are hand-tuned heuristics, not learned. In production they would be
A/B-tuned against the North Star Metric (Trending-Originated Engaged Sessions per DAU).
"""
import os

# -- LLM --
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001")

# -- Heat sub-score (internal vs external mix) --
# Internal weighted higher: it's our actual Bharat audience.
# External leads in time (catches breaking trends early) but doesn't reflect Bharat.
INTERNAL_HEAT_WEIGHT = 0.6
EXTERNAL_HEAT_WEIGHT = 0.4

# -- External heat formula components --
# Cross-source weighted highest: corroboration across independent sources is
# the strongest defense against a single noisy/gamed source.
EXTERNAL_WEIGHTS = {
    "cross_source":    0.35,
    "signal_strength": 0.30,
    "log_volume":      0.15,
    "recency":         0.20,
}

# -- Affinity values for the default Hindi-speaking user segment --
# Prototype uses topical locality as a proxy for real per-user personalization.
AFFINITY_BY_RELEVANCE = {
    "indian":                 1.00,
    "global_viral_in_india":  0.80,
    # foreign_obscure and unsafe are filtered out before scoring.
}

# -- Pipeline tuning --
TARGET_TAG_COUNT = 12          # Min 10 per assignment; 12 gives headroom for filtering
MAX_PER_CATEGORY = 5           # ~40% cap → prevents all-cricket lists
CACHE_TTL_SECONDS = 600        # 10-min runtime cache (NOT build-time)
RECENCY_HALF_LIFE_HOURS = 8
COOLDOWN_DECAY = 0.05          # Per-hour decay for tags persisting in top-10

# -- External source config --
SUBREDDITS = ["india", "IndiaSpeaks", "Cricket", "bollywood"]
NEWS_COUNTRY = "in"
SOURCE_TIMEOUT_SECONDS = 8

# -- Category enum (fixed, so UI can map to icons/colors reliably) --
CATEGORIES = [
    "sports", "news", "entertainment", "festival",
    "finance", "weather", "tech", "devotional", "other",
]
