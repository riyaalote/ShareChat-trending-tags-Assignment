# ShareChat Trending Tags — Part 1 (the brain)

A system that on every invocation pulls live data from real sources and returns 12 ranked trending tags in Hindi, with metadata to power the feed UI.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env            # add ANTHROPIC_API_KEY (required), NEWSAPI_KEY (free, recommended)
python main.py                  # CLI: pretty-prints + emits JSON
uvicorn api:app --reload        # API: GET http://localhost:8000/api/trends
```

## North Star Metric

**Trending-Originated Engaged Sessions per DAU** — a user tapped a trending tag AND consumed qualifying content (≥30s watch, or like / share / comment / follow). CTR is explicitly **not** the NSM: optimizing CTR surfaces ragebait. The ranker is shaped to move engaged sessions, with guardrails on bounce rate, safety incidents, category entropy, and list turnover.

## Workflow diagram

```
  ┌────────────────────────────┐     ┌──────────────────────────────┐
  │  External (live, real)     │     │  Internal — ShareChat        │
  │  • Google Trends India     │     │  (mocked for prototype)      │
  │  • NewsAPI (country=in)    │     │  • view/post/share velocity  │
  │  • Reddit r/india +3       │     │    vs each tag's baseline    │
  └─────────────┬──────────────┘     └─────────────┬────────────────┘
                │                                  │
                └──────────────┬───────────────────┘
                               ▼
              ┌──────────────────────────────────┐
              │  Normalize → common 0–1 shape    │
              │  per-source min-max scaling      │
              └────────────────┬─────────────────┘
                               ▼
              ┌──────────────────────────────────┐
              │  Cluster + label (LLM call #1)   │
              │  groups items into topics AND    │
              │  returns relevance + safety tag  │
              └────────────────┬─────────────────┘
                               ▼
              ┌──────────────────────────────────┐
              │  Label cluster TYPE              │
              │  matched / internal / external   │
              └────────────────┬─────────────────┘
                               ▼
       ┌─────────────────────────────────────────────────────┐
       │  PES = Heat × ContentReadiness × Affinity           │
       │  Heat = 0.6·internal + 0.4·external                 │
       │  External = 0.35·cross_source + 0.30·signal +       │
       │             0.15·log_volume + 0.20·recency          │
       │  ContentReadiness = posts + Hindi% + creators       │
       │  Affinity = 1.0 indian / 0.8 global-viral-in-india  │
       └────────────────────────┬────────────────────────────┘
                                ▼
              ┌──────────────────────────────────┐
              │  Hard gates                      │
              │  drop foreign_obscure + unsafe   │
              └────────────────┬─────────────────┘
                               ▼
              ┌──────────────────────────────────┐
              │  Hindi metadata (LLM call #2)    │
              │  tag + description + category    │
              └────────────────┬─────────────────┘
                               ▼
              ┌──────────────────────────────────┐
              │  Rank + category cap (≤5 / 12)   │
              │  → top 12 → JSON, 10-min cache   │
              └──────────────────────────────────┘
```

## How it decides what's trending

### Sources (real-time, fetched per request — never cached at build time)

| Source | Why |
|---|---|
| **Google Trends India** (`pytrends`, `geo='IN'`) | Best single signal for what India is searching *right now*. Highest-trust intent signal. |
| **NewsAPI** (`country=in`) | Mainstream-coverage / legitimacy signal. Catches breaking news (#RBIRepoRateCut) the moment it lands. |
| **Reddit India subs** (public JSON, no key) | Social-virality proxy. X is paywalled; Reddit is free and live. Honest caveat: Reddit India skews urban/English — opposite of ShareChat's core audience. |
| **ShareChat internal** (mocked) | View/post/share velocity vs each tag's own baseline. Mocked plausibly; production = on-platform telemetry. |

### Ranking — Predicted Engaged Sessions (PES), not raw heat

```
PES = Heat × ContentReadiness × Affinity
```

Three factors, **multiplicative** because an engaged session requires all three:

- **Heat** — *will the user tap?*
  - `0.6 · internal + 0.4 · external` (weights renormalize if a signal is absent; +0.05 corroboration bonus when both agree)
  - External: `0.35 cross_source + 0.30 signal_strength + 0.15 log_volume + 0.20 recency`
- **ContentReadiness** — *is there good content under the tag?*
  - Recent post count + Hindi fraction + creator count, from internal telemetry. External-only topics (no tag yet) get a low default of 0.30: tapping a thin tag ends the session.
- **Affinity** — *does this segment care?*
  - 1.0 for `indian`, 0.8 for `global_viral_in_india`. Real per-user personalization (language / region / interest cluster) is the v2 path.

### Weights — why these

- **Internal > external (0.6 / 0.4)** — internal is Bharat actually engaging. External leads in time (catches breaking trends early) but doesn't reflect this audience.
- **Cross-source highest in external (0.35)** — corroboration across independent sources is the best defense against a single noisy or gamed source.
- **Multiplicative PES, not additive** — additive lets a hot tag with no content slip through. Multiplicative kills it, correctly.
- **All weights are hand-tuned heuristics.** Production would A/B-test them against the NSM.

### Filters (gates, not score components)

- **Relevance** — keep `indian` and `global_viral_in_india`, drop `foreign_obscure`. Note: a foreign topic only survives if it cleared the gate (genuinely viral in India per the LLM judgment). This is the #StrangerThings5 vs obscure-foreign-story distinction.
- **Safety** — drop NSFW, sectarian incidents, tragedy-exploitation. ShareChat is a mass consumer app; a trending system amplifies what it surfaces.
- **Category cap** — no category > ~40% (≤5 of 12). Prevents all-cricket lists.
- Relevance + safety are returned by **the same LLM call** that clusters, saving a round-trip.

## Per-stage tech choices

| Stage | Tech / API | Why |
|---|---|---|
| External fetch | `pytrends`, `requests` + NewsAPI, Reddit JSON | Free / near-free, real-time, India-scoped. Every fetcher is wrapped in timeout + try/except; one source dying does not break the system. |
| Internal fetch | `mock_internal.py` | No ShareChat access; mock is clearly labelled, same shape production would return, weighted at 0.6 as production would weight it. |
| Normalize | Per-source min-max → 0–1 | Trends rank, Reddit upvotes, news article count aren't comparable raw. |
| Cluster + label | One Anthropic API call (Haiku 4.5) | Handles Hindi/English mixing well; one call also returns the relevance + safety label. Embeddings + clustering is the more "principled" production path; LLM is the pragmatic choice for a 10–14h build. |
| Heat scoring | Hand-tuned weighted formula | Transparent and debuggable. No training labels exist for "was this a good trend," so ML here would be cargo-culting. |
| ContentReadiness | Internal post / creator / Hindi% counts | Closes the "hot tag, no content" failure mode that a heat-only ranker can't see. |
| Affinity | Topical locality (relevance label) | Real personalization needs user data; topical locality is the honest proxy. |
| Diversity rerank | Category cap + (planned) cooldown | Prevents monoculture; cooldown breaks the reflexive creator-loop where surfacing a tag drives creators to it, inflating its internal signal. |
| Hindi metadata | Second Anthropic call (Haiku 4.5) | LLM beats translation API: writes natural punchy hashtags, fluent descriptions, picks from a fixed category enum. |
| Cache | In-memory dict, 10-min TTL | **Runtime, not build-time** (per assignment constraint). Production = Redis. |
| Serve | FastAPI + uvicorn | Trivial mobile-prototype consumption; CORS open. |

## Assumptions

- **No access to ShareChat internal telemetry.** Mocked with plausible cricket / festival / devotional / weather / news activity. The Heat formula weights it at 0.6, exactly as production would.
- **"Hindi user segment" is the default audience.** No per-user personalization in the prototype.
- **X / Twitter API paywalled** → Reddit is the social-virality proxy. Stated honestly: Reddit's audience is the opposite of Bharat.
- **`pytrends` is unofficial.** Failure is expected behavior; News + Reddit + internal carry the system if Trends breaks. Graceful degradation tested.
- **LLM weights and Affinity values are heuristics** — would be A/B-tuned against the NSM in production.

## What I'd build next (4 weeks)

1. **Real personalization (Affinity).** Per-user language, region, interest cluster. Biggest single lift to the NSM.
2. **Negative signals into PES.** Skip rate, "not interested" taps, user reports — currently invisible.
3. **Adversarial / coordinated-gaming detection.** Per-creator caps on signal contribution, anomaly detection.
4. **Explore–exploit slot.** 1 of 12 reserved for testing uncertain tags. Without exploration the system compounds on what it already knows.
5. **Time-of-day priors.** Devotional in mornings, OTT at night, cricket on match days.
6. **Tag-fatigue cooldown** (stubbed in config) — formal decay for tags that persist in top-10, to break the creator-reflexive loop.
7. **Offline eval harness.** Score historical lists against actual engagement before changing any weight.
8. **Pre-computed pre-stage.** Move clustering to a periodic background job so `/api/trends` latency drops to <100ms.

## File map

```
trending-tags/
├── README.md            ← this file
├── requirements.txt
├── .env.example
├── main.py              ← CLI: python main.py
├── api.py               ← FastAPI: GET /api/trends
├── config.py            ← all weights and thresholds
├── sources.py           ← 3 external fetchers, defensive
├── mock_internal.py     ← mocked ShareChat tag activity
└── pipeline.py          ← cluster → score → filter → rank → Hindi
```

## GenAI disclosure

This project was built with Claude (Anthropic) as the pair-programmer for both the system design and the code. The pipeline itself uses Claude Haiku 4.5 for clustering, relevance/safety labeling, and Hindi metadata generation.
