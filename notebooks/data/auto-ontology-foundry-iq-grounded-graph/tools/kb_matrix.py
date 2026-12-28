"""Run the WWI smoke questions against a knowledge base under several retrieve configurations.

Every (config, case, repeat) is one live ``retrieve`` call. Results are graded with
tools/scoring.py and written as JSONL plus a per-config summary, so before/after
claims come from the same questions and graders.

Example:
  python tools/kb_matrix.py --endpoint https://<svc>.search.windows.net --kb <kb> --ks <ks> \
      --configs plugin-default,fixed --repeats 3 --out results/matrix
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from auth import credential as cached_credential  # noqa: E402
from kb_probe import answer_text, build_body, retrieve  # noqa: E402
from scoring import grade  # noqa: E402

HERE = Path(__file__).resolve().parent.parent
MULTIHOP_IDS = ("Which suppliers supply the stock items involved in delivery escalations raised by customers "
                "urn:wwi:sales.customers:1 (Tailspin HQ) and urn:wwi:sales.customers:401 (Wingtip HQ)?")

# Request-level settings. "plugin-default" reproduces entity-graph-consume --query-mode kb (v0.3.9).
CONFIGS = {
    "plugin-default": dict(max_output=20000, max_output_field="maxOutputSize", max_runtime=180, hydrate_top=10),
    "kb-defaults": dict(),
    "out60k": dict(max_output=60000, max_output_field="maxOutputSize", max_runtime=180, hydrate_top=10),
    "no-hydrate": dict(max_runtime=180),
    "medium": dict(effort="medium", max_runtime=180),
    "medium-no-hydrate": dict(effort="medium", max_runtime=180),
}


def graph_status(response: dict) -> dict:
    runs = [a for a in response.get("activity") or [] if a.get("type") == "graphSearch"]
    kept = [a for a in runs if (a.get("graphSearchArguments") or {}).get("outcome") == "Success"
            and (a.get("count") or 0) > 0 and not a.get("warning") and not a.get("error")]
    return {
        "graph_calls": len(runs),
        "graph_rows_used": bool(kept),
        "graph_dropped": any("did not fit" in (a.get("warning") or "") for a in runs),
        "graph_timeout": any("timed out" in json.dumps(a.get("error") or "") for a in runs),
        "gql": [(a.get("graphSearchArguments") or {}).get("gql") for a in runs],
    }


def cases(include_id_variant: bool) -> list[dict]:
    manifest = json.loads((HERE / "facts-manifest.json").read_text(encoding="utf-8"))
    items = [{"id": c["id"], "variant": "names", "question": c["question"]} for c in manifest["smoke_cases"]]
    if include_id_variant:
        items.append({"id": "multi-hop", "variant": "ids", "question": MULTIHOP_IDS})
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--ks")
    parser.add_argument("--configs", default="plugin-default,kb-defaults")
    parser.add_argument("--cases", help="comma-separated case ids (default: all)")
    parser.add_argument("--id-variant", action="store_true", help="also ask multi-hop with canonical IDs")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    credential = cached_credential()
    wanted = set(args.cases.split(",")) if args.cases else None
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    with (args.out / "runs.jsonl").open("w", encoding="utf-8") as sink:
        for config in args.configs.split(","):
            settings = CONFIGS[config]
            for case in cases(args.id_variant):
                if wanted and case["id"] not in wanted:
                    continue
                for repeat in range(args.repeats):
                    body = build_body(case["question"], ks_name=args.ks if settings.get("hydrate_top") else None,
                                      **settings)
                    response, elapsed = retrieve(args.endpoint.rstrip("/"), args.kb, body, credential)
                    if "http_status" in response:
                        row = {"config": config, **case, "repeat": repeat, "http_error": response}
                    else:
                        answer = answer_text(response)
                        row = {"config": config, **case, "repeat": repeat, "elapsed_s": round(elapsed, 1),
                               "answer": answer, "references": len(response.get("references") or []),
                               **grade(case["id"], answer), **graph_status(response)}
                    rows.append(row)
                    sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                    sink.flush()
                    print(f"{config:18} {case['id']:16} {case['variant']:5} r{repeat} "
                          f"pass={row.get('pass')} graph={row.get('graph_rows_used')} "
                          f"dropped={row.get('graph_dropped')} timeout={row.get('graph_timeout')} "
                          f"{row.get('elapsed_s')}s :: {row.get('reason', row.get('http_error'))}")
    write_summary(rows, args.out)
    return 0


def write_summary(rows: list[dict], out: Path) -> dict:
    summary: dict = {}
    for row in rows:
        key = f"{row['config']}|{row['id']}|{row['variant']}"
        s = summary.setdefault(key, {"runs": 0, "pass": 0, "graph_rows_used": 0, "graph_backed_pass": 0,
                                     "graph_dropped": 0, "graph_timeout": 0})
        s["runs"] += 1
        for field in ("pass", "graph_rows_used", "graph_dropped", "graph_timeout"):
            s[field] += int(bool(row.get(field)))
        s["graph_backed_pass"] += int(bool(row.get("pass") and row.get("graph_rows_used")))
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return summary


def regrade(out: Path) -> None:
    rows = [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines() if line]
    for row in rows:
        if "answer" in row:
            row.update(grade(row["id"], row["answer"]))
    (out / "runs.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                    encoding="utf-8")
    write_summary(rows, out)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--regrade":
        sys.stdout.reconfigure(encoding="utf-8")
        regrade(Path(sys.argv[2]))
        sys.exit(0)
    sys.exit(main())
