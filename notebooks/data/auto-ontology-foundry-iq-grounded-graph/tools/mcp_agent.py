"""Minimal agent over the Foundry IQ knowledge-base MCP endpoint, chained into WWI SQL.

Two modes:

  direct  - list the KB MCP tools and call knowledge_base_retrieve once per smoke
            question; grade each answer with tools/scoring.py.
  agent   - a small tool loop on an Azure OpenAI chat deployment. The model has three
            tools: kb_retrieve (the KB MCP endpoint), supplier_on_time_rate and
            stock_item_activity (DuckDB SQL over public WWI tables keyed by the same
            urn:wwi row IDs the graph is grounded to). It must resolve names to IDs in
            the KB, then pass the IDs, not names, to SQL.

Auth is Entra only. Search: bearer for https://search.azure.com/.default; the caller
needs Search Index Data Reader at service scope (KB-scoped roles don't authorize MCP).
Model: bearer for https://cognitiveservices.azure.com/.default with Cognitive Services
OpenAI User (or Foundry User) on the AI resource. No keys are read or stored.

Example:
  python tools/mcp_agent.py direct --endpoint https://<svc>.search.windows.net --kb <kb> --out results/direct.json
  python tools/mcp_agent.py agent --endpoint ... --kb <kb> --aoai https://<res>.openai.azure.com --deployment <chat-deployment> --out results/agent.json
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path

from mcp import ClientSession

try:  # mcp >= 2: headers go on a caller-supplied httpx2 client
    import httpx2
    from mcp.client.streamable_http import streamable_http_client
    _NEW_TRANSPORT = True
except ImportError:  # mcp 1.x
    from mcp.client.streamable_http import streamablehttp_client
    _NEW_TRANSPORT = False

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auth import credential  # noqa: E402
import scoring  # noqa: E402
import wwi_metrics  # noqa: E402

API_VERSION = "2026-11-01-preview"
SEARCH_SCOPE = "https://search.azure.com/.default"
AOAI_SCOPE = "https://cognitiveservices.azure.com/.default"
MANIFEST = Path(__file__).resolve().parent.parent / "facts-manifest.json"

TARGET_QUESTION = (
    "Which suppliers supply the stock items involved in the delivery escalations from Tailspin HQ and "
    "Wingtip HQ, and what is each supplier's on-time purchase-order delivery rate? Also give Q2 2016 "
    "units issued for those stock items."
)

SYSTEM = """You answer questions about Wide World Importers by combining two sources.
1. kb_retrieve: a Foundry IQ knowledge base over contracts, escalations and policies. Its entity
   graph is grounded to canonical row ids urn:wwi:<schema.table>:<key> (for example
   urn:wwi:purchasing.suppliers:12) and urn:demo:<kind>:<code> for document-only entities.
2. supplier_on_time_rate and stock_item_activity: SQL metrics over the WWI database. They accept
   canonical urn:wwi ids only, never names.
Always resolve entities with kb_retrieve first, then pass the urn:wwi ids it returns to the SQL
tools. Never guess an id. Cite documents by their ref_id or file name, and name the SQL tool for each
number. Keep the answer short."""

TOOLS = [
    {"type": "function", "function": {
        "name": "kb_retrieve",
        "description": "Ask the Foundry IQ knowledge base (documents + grounded entity graph) a natural-language question.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "supplier_on_time_rate",
        "description": "On-time receipt rate of one supplier's purchase orders (SQL over WWI). Takes urn:wwi:purchasing.suppliers:<key>.",
        "parameters": {"type": "object", "properties": {"supplier_urn": {"type": "string"}}, "required": ["supplier_urn"]}}},
    {"type": "function", "function": {
        "name": "stock_item_activity",
        "description": "Units issued per stock item in Q2 2016 plus each item's SupplierID (SQL over WWI). Takes urn:wwi:warehouse.stockitems:<key> ids.",
        "parameters": {"type": "object", "properties": {"stock_item_urns": {"type": "array", "items": {"type": "string"}}},
                       "required": ["stock_item_urns"]}}},
]


def mcp_url(endpoint: str, kb: str) -> str:
    return f"{endpoint.rstrip('/')}/knowledgebases/{kb}/mcp?api-version={API_VERSION}"


def _text(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content if getattr(c, "type", "") == "text")


class KbMcp:
    """One streamable-HTTP MCP session to the KB, authenticated with an Entra bearer token."""

    def __init__(self, endpoint: str, kb: str) -> None:
        self.url = mcp_url(endpoint, kb)

    async def __aenter__(self):
        headers = {"Authorization": f"Bearer {credential().bearer(SEARCH_SCOPE)}"}
        self._stack = contextlib.AsyncExitStack()
        if _NEW_TRANSPORT:
            http = await self._stack.enter_async_context(httpx2.AsyncClient(headers=headers, timeout=300))
            streams = await self._stack.enter_async_context(streamable_http_client(self.url, http_client=http))
        else:
            streams = await self._stack.enter_async_context(
                streamablehttp_client(self.url, headers=headers, timeout=60, sse_read_timeout=300))
        read, write = streams[0], streams[1]
        self._session = await self._stack.enter_async_context(ClientSession(read, write))
        await self._session.initialize()
        return self

    async def __aexit__(self, *exc):
        await self._stack.__aexit__(*exc)

    async def tools(self) -> list[dict]:
        listed = await self._session.list_tools()
        return [{"name": t.name, "description": t.description, "input_schema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)} for t in listed.tools]

    async def retrieve(self, query: str) -> str:
        return await self._call(query)

    async def _call(self, query: str) -> str:
        schema = self._schema or {}
        props = schema.get("properties", {})
        if "query_variants" in props:
            args = {"query_variants": [query[:400]]}
        elif "queries" in props:
            args = {"queries": [query]}
        elif "query" in props:
            args = {"query": query}
        elif "intents" in props:
            args = {"intents": [query]}
        else:
            first = next(iter(props), "query")
            args = {first: [query] if props.get(first, {}).get("type") == "array" else query}
        result = await self._session.call_tool("knowledge_base_retrieve", args)
        if getattr(result, "is_error", None) or getattr(result, "isError", None):
            raise RuntimeError(_text(result)[:500])
        return _text(result)

    _schema: dict | None = None


async def open_kb(endpoint: str, kb: str) -> tuple[KbMcp, list[dict]]:
    client = await KbMcp(endpoint, kb).__aenter__()
    tools = await client.tools()
    client._schema = next((t["input_schema"] for t in tools if t["name"] == "knowledge_base_retrieve"), None)
    return client, tools


def split_mcp_text(text: str) -> tuple[str, list[dict]]:
    """Split the MCP tool text into the synthesized answer and its reference records.

    The KB MCP tool returns the answer followed by one JSON line per reference
    ({"kind":"reference","ref_id":..,"uri":..}). Grading must see only the answer:
    reference snippets contain unrelated negative wording.
    """
    answer_lines, refs = [], []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('{"kind":"reference"'):
            try:
                refs.append(json.loads(stripped))
                continue
            except json.JSONDecodeError:
                pass
        answer_lines.append(line)
    return "\n".join(answer_lines).strip(), refs


def grade_mcp(case_id: str, text: str) -> dict:
    answer, refs = split_mcp_text(text)
    graded = scoring.grade(case_id, answer)
    graph_refs = [r for r in refs if str(r.get("uri", "")).startswith("mcp://graphsearch/")]
    graded.update({"references": len(refs), "graph_references": len(graph_refs),
                   "document_references": len(refs) - len(graph_refs),
                   "graph_backed": bool(graph_refs)})
    return graded


async def run_direct(args) -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    client, tools = await open_kb(args.endpoint, args.kb)
    runs = []
    try:
        for case in manifest["smoke_cases"]:
            for repeat in range(args.repeats):
                start = time.perf_counter()
                try:
                    text = await client.retrieve(case["question"])
                    error = None
                except Exception as exc:  # recorded, not raised: the matrix keeps going
                    text, error = "", str(exc)[:500]
                graded = grade_mcp(case["id"], text)
                runs.append({"case": case["id"], "repeat": repeat, "seconds": round(time.perf_counter() - start, 1),
                             "error": error, "chars": len(text), **graded, "answer": text})
    finally:
        await client.__aexit__(None, None, None)
    return {"mode": "direct", "mcp_url": mcp_url(args.endpoint, args.kb), "tools": tools,
            "summary": summarize(runs), "runs": runs}


def summarize(runs: list[dict]) -> dict:
    summary = {}
    for run in runs:
        s = summary.setdefault(run["case"], {"runs": 0, "pass": 0, "graph_backed_pass": 0, "errors": 0})
        s["runs"] += 1
        s["pass"] += int(bool(run.get("pass")))
        s["graph_backed_pass"] += int(bool(run.get("pass")) and bool(run.get("graph_backed")))
        s["errors"] += int(bool(run.get("error")))
    return summary


def regrade(path: Path) -> dict:
    """Re-run the graders over a saved direct-mode result without calling the service."""
    data = json.loads(path.read_text(encoding="utf-8"))
    keep = ("case", "repeat", "seconds", "error", "chars", "answer")
    for i, run in enumerate(data["runs"]):
        base = {k: run[k] for k in keep if k in run}
        base.update(grade_mcp(run["case"], run["answer"]))
        data["runs"][i] = base
    data["summary"] = summarize(data["runs"])
    return data


def _sql_tool(name: str, arguments: dict) -> dict:
    if name == "supplier_on_time_rate":
        return wwi_metrics.supplier_on_time_rate(arguments["supplier_urn"])
    if name == "stock_item_activity":
        return wwi_metrics.stock_item_activity(list(arguments["stock_item_urns"]))
    raise ValueError(name)


async def run_agent(args) -> dict:
    from openai import AzureOpenAI

    model = AzureOpenAI(azure_endpoint=args.aoai, api_version=args.aoai_api_version,
                        azure_ad_token_provider=lambda: credential().bearer(AOAI_SCOPE))
    client, tools = await open_kb(args.endpoint, args.kb)
    question = args.question or TARGET_QUESTION
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]
    trace = []
    try:
        for _ in range(args.max_turns):
            response = model.chat.completions.create(model=args.deployment, messages=messages, tools=TOOLS)
            message = response.choices[0].message
            messages.append(message.model_dump(exclude_none=True))
            if not message.tool_calls:
                break
            for call in message.tool_calls:
                arguments = json.loads(call.function.arguments or "{}")
                start = time.perf_counter()
                try:
                    if call.function.name == "kb_retrieve":
                        output = await client.retrieve(arguments["query"])
                    else:
                        output = json.dumps(_sql_tool(call.function.name, arguments), default=str)
                    error = None
                except Exception as exc:
                    output, error = json.dumps({"error": str(exc)[:500]}), str(exc)[:500]
                trace.append({"tool": call.function.name, "arguments": arguments, "error": error,
                              "seconds": round(time.perf_counter() - start, 1), "output": output[:6000]})
                messages.append({"role": "tool", "tool_call_id": call.id, "content": output[:24000]})
    finally:
        await client.__aexit__(None, None, None)
    answer = messages[-1].get("content") if isinstance(messages[-1], dict) else None
    sql_calls = [t for t in trace if t["tool"] != "kb_retrieve"]
    checks = {
        "kb_called_first": bool(trace) and trace[0]["tool"] == "kb_retrieve",
        "sql_called_with_supplier_12": any(t["arguments"].get("supplier_urn") == "urn:wwi:purchasing.suppliers:12" for t in sql_calls),
        "sql_called_with_items_4_5": any({"urn:wwi:warehouse.stockitems:4", "urn:wwi:warehouse.stockitems:5"}
                                         <= set(t["arguments"].get("stock_item_urns", [])) for t in sql_calls),
        "answer_names_supplier": bool(answer) and "phone company" in answer.lower(),
        "answer_has_on_time_rate": bool(answer) and ("100" in answer or "5/5" in answer or "5 of 5" in answer),
        "answer_cites": bool(answer) and scoring.cited(answer),
    }
    return {"mode": "agent", "question": question, "deployment": args.deployment, "mcp_url": mcp_url(args.endpoint, args.kb),
            "checks": checks, "pass": all(checks.values()), "answer": answer, "trace": trace}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["direct", "agent", "regrade"])
    parser.add_argument("--endpoint")
    parser.add_argument("--kb")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--aoai")
    parser.add_argument("--aoai-api-version", default="2025-04-01-preview")
    parser.add_argument("--deployment", default=os.environ.get("AZURE_OPENAI_DEPLOYMENT"))
    parser.add_argument("--question")
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if args.mode != "regrade" and not (args.endpoint and args.kb):
        parser.error("--endpoint and --kb are required")
    if args.mode == "agent" and not args.aoai:
        parser.error("--aoai is required for agent mode")
    if args.mode == "regrade":
        result = regrade(Path(args.out))
    else:
        result = asyncio.run(run_direct(args) if args.mode == "direct" else run_agent(args))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    brief = {k: v for k, v in result.items() if k in ("summary", "checks", "pass", "answer")}
    if args.mode == "direct":
        brief["tools"] = [{"name": t["name"], "input_schema": t["input_schema"]} for t in result["tools"]]
    print(json.dumps(brief, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
