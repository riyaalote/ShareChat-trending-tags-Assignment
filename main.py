"""CLI entry: `python main.py`

Runs the pipeline once and pretty-prints the ranked Hindi tags.
Use this output for the screenshot deliverable.
"""
from __future__ import annotations

import json
import logging
import sys

from pipeline import run_pipeline


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
        stream=sys.stderr,
    )
    results = run_pipeline()
    if not results:
        print("No trends returned. Check API keys and network.", file=sys.stderr)
        return 1

    print("\n" + "=" * 64)
    print("  TRENDING ON SHARECHAT — HINDI FEED")
    print("=" * 64)
    for r in results:
        print(f"\n  {r['rank']:>2}.  {r['tag']}   [{r['category']}]  "
              f"PES {r['pes_score']}  ({r['type']})")
        print(f"      {r['description']}")
        print(f"      sources: {', '.join(r['sources'])}")
        c = r["components"]
        print(f"      heat {c['heat']} · readiness {c['content_readiness']} · affinity {c['affinity']}")
    print("\n" + "=" * 64 + "\n")

    # Also emit JSON to stdout for piping / capturing
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
