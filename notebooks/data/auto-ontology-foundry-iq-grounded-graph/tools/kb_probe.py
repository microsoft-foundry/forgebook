"""Call a Foundry IQ knowledge base ``retrieve`` with explicit settings and summarize the result.

Used to diagnose why KB mode failed multi-hop questions: it varies output limits,
runtime budget, reasoning effort and the knowledge-source graph parameters, and
reports the answer, citations and any activity errors for each run.
Auth is Entra only (DefaultAzureCredential); no keys.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from auth import credential as cached_credential

API_VERSION = "2026-11-01-preview"


def build_body(question: str, *, ks_name: str | None = None, effort: str | None = None,
               max_output: int | None = None, max_output_field: str = "maxOutputSizeInTokens",
               max_runtime: int | None = None, hydrate_top: int | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": [{"type": "text", "text": question}]}],
        "includeActivity": True,
        "outputMode": "answerSynthesis",
    }
    if max_output is not None:
        body[max_output_field] = max_output
    if max_runtime is not None:
        body["maxRuntimeInSeconds"] = max_runtime
    if effort:
        body["retrievalReasoningEffort"] = {"kind": effort}
    if ks_name:
        params: dict[str, Any] = {
            "knowledgeSourceName": ks_name,
            "kind": "azureBlob",
            "includeReferences": True,
            "includeReferenceSourceData": True,
        }
        if hydrate_top is not None:
            params["graphParameters"] = {
                "includeQuery": True,
                "provenance": {"kind": "hydrate", "hydrateDocuments": {"top": hydrate_top}},
            }
        body["knowledgeSourceParams"] = [params]
    return body


def answer_text(result: dict[str, Any]) -> str:
    return "".join(item.get("text", "") for message in result.get("response") or []
                   for item in message.get("content") or [] if item.get("type") == "text")


def summarize(result: dict[str, Any], elapsed: float) -> dict[str, Any]:
    answer = answer_text(result)
    activity = result.get("activity") or []
    errors = [{"type": r.get("type"), "error": r.get("error")} for r in activity if r.get("error")]
    refs = result.get("references") or []
    return {
        "elapsed_s": round(elapsed, 1),
        "answer": answer,
        "no_results": "no matching results" in answer.lower(),
        "reference_count": len(refs),
        "reference_types": sorted({r.get("type") for r in refs if r.get("type")}),
        "cited_ref_ids": sorted({int(x) for x in __import__("re").findall(r"\[ref_id:(\d+)\]", answer)}),
        "activity_types": [r.get("type") for r in activity],
        "activity_errors": errors,
        "warnings": result.get("warnings") or [],
    }


def retrieve(endpoint: str, kb: str, body: dict[str, Any], credential: Any) -> tuple[dict[str, Any], float]:
    token = credential.get_token("https://search.azure.com/.default").token
    started = time.perf_counter()
    response = httpx.post(
        f"{endpoint}/knowledgebases/{kb}/retrieve?api-version={API_VERSION}",
        json=body, headers={"Authorization": f"Bearer {token}"},
        timeout=max(90, int(body.get("maxRuntimeInSeconds") or 60) + 60),
    )
    elapsed = time.perf_counter() - started
    if response.is_error:
        return {"http_status": response.status_code, "error": response.text[:2000]}, elapsed
    return response.json(), elapsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--ks", help="knowledge source name for knowledgeSourceParams")
    parser.add_argument("--question", required=True)
    parser.add_argument("--effort", choices=("minimal", "low", "medium"))
    parser.add_argument("--max-output", type=int)
    parser.add_argument("--max-output-field", default="maxOutputSizeInTokens",
                        choices=("maxOutputSizeInTokens", "maxOutputSize"))
    parser.add_argument("--max-runtime", type=int)
    parser.add_argument("--hydrate-top", type=int)
    parser.add_argument("--label", default="run")
    parser.add_argument("--raw-out", type=Path, help="write the raw request/response JSON here")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    body = build_body(args.question, ks_name=args.ks, effort=args.effort, max_output=args.max_output,
                      max_output_field=args.max_output_field, max_runtime=args.max_runtime,
                      hydrate_top=args.hydrate_top)
    result, elapsed = retrieve(args.endpoint.rstrip("/"), args.kb, body, cached_credential())
    if args.raw_out:
        args.raw_out.parent.mkdir(parents=True, exist_ok=True)
        args.raw_out.write_text(json.dumps({"request": body, "response": result}, indent=2), encoding="utf-8")
    if "http_status" in result:
        print(json.dumps({"label": args.label, **result}, indent=2))
        return 1
    print(json.dumps({"label": args.label, "settings": {k: v for k, v in body.items() if k != "messages"},
                      **summarize(result, elapsed)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
