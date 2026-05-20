"""
External source fetchers.

Each fetcher:
- Runs at REQUEST TIME (freshness constraint — never cached at build).
- Has a timeout.
- Catches every exception and returns [] on failure, with a log line.
- Returns items in the common normalized shape (see normalize_raw).

Sources chosen for diversity of signal *type*, not count:
- Google Trends India = search interest (highest-trust intent signal)
- NewsAPI            = mainstream coverage / legitimacy signal
- Reddit India subs  = social-virality proxy (X is paywalled)
"""
from __future__ import annotations

import logging
import math
import os
import time
from datetime import datetime, timezone
from typing import Any

import requests

from config import SUBREDDITS, NEWS_COUNTRY, SOURCE_TIMEOUT_SECONDS

log = logging.getLogger(__name__)


def normalize_raw(
    raw_text: str,
    source: str,
    rank_or_score: float,
    source_max: float,
    timestamp: str | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Convert any source's native item to the common pipeline shape.

    source_strength is the native metric scaled 0-1 *within that source* so
    Trends rank, Reddit upvotes, and news article count become comparable.
    """
    strength = max(0.0, min(1.0, rank_or_score / source_max)) if source_max > 0 else 0.0
    return {
        "raw_text": raw_text.strip(),
        "source": source,
        "source_strength": strength,
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        "url": url,
    }


# --------------------------------------------------------------------------- #
# Google Trends India                                                          #
# --------------------------------------------------------------------------- #
def fetch_google_trends() -> list[dict[str, Any]]:
    """Pull India daily trending searches via pytrends.

    pytrends is unofficial — Google can rate-limit or break it. We treat
    failure as expected and degrade gracefully.
    """
    try:
        from pytrends.request import TrendReq

        pytrends = TrendReq(hl="en-IN", tz=330, timeout=(4, SOURCE_TIMEOUT_SECONDS))
        df = pytrends.trending_searches(pn="india")
        if df is None or df.empty:
            return []

        items = []
        n = len(df)
        for rank, query in enumerate(df[0].tolist()):
            # Rank 1 → strength 1.0, decays linearly toward 0.3 by the bottom
            decayed = 1.0 - (rank / max(n, 1)) * 0.7
            items.append(
                normalize_raw(
                    raw_text=str(query),
                    source="google_trends",
                    rank_or_score=decayed,
                    source_max=1.0,
                )
            )
        log.info("google_trends: %d items", len(items))
        return items
    except Exception as e:
        log.warning("google_trends FAILED (%s) — continuing without it", e)
        return []


# --------------------------------------------------------------------------- #
# NewsAPI — India headlines                                                    #
# --------------------------------------------------------------------------- #
def fetch_news() -> list[dict[str, Any]]:
    """Top India headlines from NewsAPI. Free tier: 100 req/day."""
    api_key = os.getenv("NEWSAPI_KEY")
    if not api_key:
        log.warning("news: NEWSAPI_KEY not set — skipping source")
        return []

    try:
        resp = requests.get(
            "https://newsapi.org/v2/top-headlines",
            params={"country": NEWS_COUNTRY, "pageSize": 50, "apiKey": api_key},
            timeout=SOURCE_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        articles = resp.json().get("articles", [])
        if not articles:
            return []

        # source_strength here is "freshness within batch": newer → stronger
        items = []
        for a in articles:
            title = a.get("title") or ""
            if not title or title == "[Removed]":
                continue
            items.append(
                normalize_raw(
                    raw_text=title,
                    source="news",
                    rank_or_score=1.0,  # equal weight; recency handled downstream
                    source_max=1.0,
                    timestamp=a.get("publishedAt"),
                    url=a.get("url"),
                )
            )
        log.info("news: %d items", len(items))
        return items
    except Exception as e:
        log.warning("news FAILED (%s) — continuing without it", e)
        return []


# --------------------------------------------------------------------------- #
# Reddit — India subs                                                          #
# --------------------------------------------------------------------------- #
def fetch_reddit() -> list[dict[str, Any]]:
    """Hot posts from India-focused subreddits via public JSON. No key needed.

    Honest caveat: Reddit India skews young/urban/English — the *opposite* of
    ShareChat's core Bharat audience. Used as a social-virality proxy only.
    """
    items: list[dict[str, Any]] = []
    headers = {"User-Agent": "trending-tags-prototype/1.0 (assignment)"}
    for sub in SUBREDDITS:
        try:
            resp = requests.get(
                f"https://www.reddit.com/r/{sub}/hot.json?limit=25",
                headers=headers,
                timeout=SOURCE_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            posts = resp.json().get("data", {}).get("children", [])
            if not posts:
                continue
            max_score = max((p["data"].get("score", 1) for p in posts), default=1)
            for p in posts:
                d = p["data"]
                title = d.get("title", "")
                if not title or d.get("stickied"):
                    continue
                ts = datetime.fromtimestamp(
                    d.get("created_utc", time.time()), tz=timezone.utc
                ).isoformat()
                items.append(
                    normalize_raw(
                        raw_text=title,
                        source="reddit",
                        rank_or_score=d.get("score", 0),
                        source_max=max_score,
                        timestamp=ts,
                        url=f"https://reddit.com{d.get('permalink', '')}",
                    )
                )
            time.sleep(0.6)  # be polite to Reddit
        except Exception as e:
            log.warning("reddit r/%s FAILED (%s) — continuing", sub, e)
            continue
    log.info("reddit: %d items across %d subs", len(items), len(SUBREDDITS))
    return items
