"""Measure how topic sampling changes which themes appear in the top 10 vector results.

Runs six broad discovery questions as top-10 vector queries against a content index whose
vector field is linked to a topic index, once per topic mode (none, balanced, diverse 0.5),
and reports how many of the seven themes appear. A document's theme is its file-name prefix
(delivery-, quality-, invoicing-, pricing-, marketing-, onboarding-); the 20 escalation-slice
documents (01-...20-) count as one theme. Entra ID only.

  python tools/topic_coverage.py --endpoint https://<search>.search.windows.net \
      --index <content index> --descriptor <published descriptor JSON> --out results/topic-coverage.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auth import credential  # noqa: E402

API_VERSION = "2026-11-01-preview"
QUESTIONS = (
    "What are the main operational problems customers raised in Q2 2016?",
    "Summarize the issues across our customer accounts this quarter.",
    "What should a VP of Supply Chain know about this quarter's customer and supplier issues?",
    "Which recurring problems show up across customer communications?",
    "Are customer delivery escalations isolated incidents or part of a broader pattern?",
    "What kinds of supplier-related problems came up this quarter?",
)
MODES = {"none": {"kind": "none"}, "balanced": {"kind": "balanced"},
         "diverse": {"kind": "diverse", "diversityFactor": 0.5}}


def theme(file_name: str) -> str:
    return "escalation-slice" if re.match(r"\d\d-", file_name) else file_name.split("-")[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--index", required=True)
    parser.add_argument("--descriptor", type=Path, required=True,
                        help="published descriptor; maps staged blob names back to file names")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    staged = json.loads(args.descriptor.read_text(encoding="utf-8"))["source_provenance"]["staged"]
    file_of = {url.rsplit("/", 1)[-1]: item["original_uri"].rsplit("/", 1)[-1] for url, item in staged.items()}
    headers = {"Authorization": f"Bearer {credential().bearer('https://search.azure.com/.default')}"}
    url = f"{args.endpoint.rstrip('/')}/indexes/{args.index}/docs/search?api-version={API_VERSION}"

    rows = []
    for question in QUESTIONS:
        for mode, topic_graph in MODES.items():
            body = {"select": "blob_url", "top": args.top,
                    "vectorQueries": [{"kind": "text", "text": question, "fields": "snippet_vector",
                                       "k": args.top, "topicGraph": topic_graph}]}
            response = httpx.post(url, headers=headers, json=body, timeout=60)
            response.raise_for_status()
            files = [file_of.get(d["blob_url"].rsplit("/", 1)[-1], d["blob_url"]) for d in response.json()["value"]]
            themes = sorted({theme(f) for f in files})
            rows.append({"question": question, "mode": mode, "themes": themes})

    summary = {mode: {"avg_themes_of_7": round(sum(len(r["themes"]) for r in rows if r["mode"] == mode) / len(QUESTIONS), 2),
                      "escalation_slice_present": f"{sum('escalation-slice' in r['themes'] for r in rows if r['mode'] == mode)}/{len(QUESTIONS)}"}
               for mode in MODES}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"summary": summary, "runs": rows}, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
