"""
MOCKED ShareChat internal tag activity.

This module simulates what ShareChat's internal telemetry would return.
In production this would be a real query against the platform's tag-activity
store (view velocity, post-creation rate, engagement, all vs each tag's
own historical baseline).

We mock it because:
1. The assignment is run by a candidate without ShareChat data access.
2. The Heat formula weights internal at 0.6 — leaving it as zero would
   silently bias the system to external trends. Mocking lets the pipeline
   exercise the real weighted-blend logic.

What's mocked: a small set of plausible tags spanning ShareChat's actual
content mix (cricket, devotional, festival, weather, OTT, finance, regional
news) with realistic velocity and content-readiness values.

What's REAL even in the mock: the structure. Same fields production would
return; same scaling (0-1); same baseline-deviation semantics.
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from typing import Any


# Seed for reproducibility within a single invocation; varies across runs.
_rng = random.Random()


def fetch_internal_activity() -> list[dict[str, Any]]:
    """Return mocked tag activity in the common pipeline shape.

    Each item represents a tag the platform sees real-time activity on,
    presented as a 'raw_text' clue (typically the tag's top recent post
    title) so it joins the clustering stage alongside external items.
    """
    # Plausible tags + their representative recent post titles.
    # These would come from the on-platform tag store in production.
    seeds = [
        # (tag, sample post title, velocity 0-1 vs baseline, post_count_24h, hindi_fraction)
        ("इंडियाvsऑस्ट्रेलिया",
         "India vs Australia 4th ODI — Kohli's century seals it",
         0.92, 4200, 0.71),
        ("मुंबईबारिश",
         "Mumbai rains: local trains delayed, waterlogging in Andheri",
         0.85, 2800, 0.83),
        ("दिवाली2026",
         "Diwali 2026 muhurat timing and puja vidhi",
         0.74, 6100, 0.94),
        ("रामनवमी",
         "Ram Navami celebration highlights from Ayodhya",
         0.42, 1500, 0.97),
        ("बॉलीवुड",
         "Latest Bollywood movie review and box office",
         0.55, 3200, 0.79),
        ("क्रिकेटनेउज़",
         "Cricket scoreboard live update IPL season",
         0.66, 5400, 0.61),
        ("शेयरबाजार",
         "Sensex Nifty closing levels and top gainers",
         0.48, 900, 0.55),
        ("मौसम",
         "North India weather forecast cold wave warning",
         0.58, 2100, 0.88),
    ]

    out: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()
    for tag, title, velocity, post_count, hindi_frac in seeds:
        # Add small jitter so successive runs aren't identical
        v = max(0.05, min(1.0, velocity + _rng.uniform(-0.05, 0.05)))
        out.append({
            "raw_text": title,
            "source": "sharechat_internal",
            "source_strength": v,           # velocity vs baseline (the heat input)
            "timestamp": now,
            "url": None,
            # Extra internal fields — used by ContentReadiness, not Heat
            "tag_name": tag,
            "post_count_24h": int(post_count + _rng.randint(-200, 200)),
            "hindi_fraction": hindi_frac,
            "creator_count_24h": int(post_count / 8),  # rough heuristic
        })
    return out
