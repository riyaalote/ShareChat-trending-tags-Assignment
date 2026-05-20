"""FastAPI server — exposes the trending tags as a JSON endpoint.

Run: `uvicorn api:app --reload`
Endpoint: GET /api/trends
"""
from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from pipeline import get_cached_trends

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="ShareChat Trending Tags", version="0.1.0")

# CORS open for the prototype — the mobile UI will fetch from a different origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.get("/api/trends")
def trends():
    """Returns top trending Hindi tags. 10-min runtime cache (NOT build-time)."""
    return get_cached_trends()


@app.get("/healthz")
def healthz():
    return {"ok": True}
