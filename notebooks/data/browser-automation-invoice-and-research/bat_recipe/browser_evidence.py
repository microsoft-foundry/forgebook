from dataclasses import dataclass
import json
import re


NATIVE_CALL_TYPES = {"browser_automation_preview_call", "browser_automation_call"}
NATIVE_OUTPUT_TYPES = {f"{kind}_output" for kind in NATIVE_CALL_TYPES}
CALL_ITEM_TYPES = NATIVE_CALL_TYPES | {"mcp_call"}
TOOL_ITEM_TYPES = CALL_ITEM_TYPES | NATIVE_OUTPUT_TYPES | {
    "mcp_list_tools", "mcp_approval_request",
}
MCP_SERVER_LABEL = "bat_toolbox"
MCP_TOOL_NAME = "browser_automation"
WORKSPACE_MCP_LABEL = "bat_workspace"
WORKSPACE_READ_TOOLS = {
    "create_browser_session", "browser_navigate", "browser_snapshot",
    "browser_find", "close_browser_session",
}
WORKSPACE_DRAFT_TOOLS = WORKSPACE_READ_TOOLS | {"browser_fill_form"}


@dataclass(frozen=True)
class BrowserObservation:
    invocation_id: str
    protocol: str
    output: str
    tool_name: str | None = None
    session_id: str | None = None
    current_url: str | None = None


def _arguments(value) -> dict:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise RuntimeError("Browser call arguments are not a JSON object")
    return value


def _appended_snapshot_url(value: str, session_id: str | None) -> tuple[str, str] | None:
    for candidate in reversed(list(re.finditer(r'\{\s*"structuredResponse"\s*:', value))):
        block_start = candidate.start()
        try:
            block = json.loads(value[block_start:])
        except json.JSONDecodeError:
            continue
        if not isinstance(block, dict) or set(block) != {"structuredResponse"}:
            continue
        response = block["structuredResponse"]
        if (not isinstance(session_id, str) or not session_id or session_id == "[REDACTED]"
                or not isinstance(response, dict)
                or response.get("toolName") != "browser_snapshot"
                or response.get("browserSessionId") != session_id):
            return None
        result = response.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("url"), str):
            return None
        return value[:block_start].rstrip(), result["url"]
    return None


def _snapshot_output(
    value: str, *, session_id: str | None = None,
) -> tuple[str, str | None]:
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        decoded = None
    if decoded is None:
        appended = _appended_snapshot_url(value, session_id)
        if appended is not None:
            return appended
        return value, None
    if not isinstance(decoded, dict):
        return value, None

    if set(decoded) == {"structuredResponse"}:
        response = decoded["structuredResponse"]
        if (isinstance(session_id, str) and session_id and session_id != "[REDACTED]"
                and isinstance(response, dict)
                and response.get("toolName") == "browser_snapshot"
                and response.get("browserSessionId") == session_id):
            result = response.get("result")
            if isinstance(result, dict) and isinstance(result.get("url"), str):
                return value, result["url"]

    structured = decoded.get("structuredContent")
    if not isinstance(structured, dict):
        structured = {}
    current_url = structured.get("current_url")
    if current_url is None and isinstance(decoded.get("content"), list):
        current_url = decoded.get("current_url")

    content = []
    for item in decoded.get("content", []):
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text")
            if isinstance(text, str):
                content.append(text)
    for key in ("snapshot", "text", "output"):
        text = structured.get(key)
        if isinstance(text, str):
            content.append(text)
    if not content:
        content = [value]
    return "\n".join(content), current_url if isinstance(current_url, str) else None


def reconcile_tool_items(stream_items: list[dict], final_items: list[dict]) -> list[dict]:
    items = {}
    for item in stream_items + final_items:
        if item.get("type") not in {"message", "reasoning"}:
            key = item.get("id") or (item.get("type"), item.get("call_id"))
            items[key] = item
    return list(items.values())


def checked_output(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("BAT returned empty or missing tool output; browser outcome unverified")
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        decoded = None
    if isinstance(decoded, dict) and (
        decoded.get("error") or decoded.get("isError") is True
        or decoded.get("status") in ("error", "failed")
    ):
        raise RuntimeError("BAT returned a tool error, not successful browser evidence")
    return value


def browser_observations(evidence: list[dict], *, mode: str | None = None) -> list[BrowserObservation]:
    if any(not isinstance(item, dict) or item.get("type") not in TOOL_ITEM_TYPES
           for item in evidence):
        raise RuntimeError("Malformed or unsupported BAT evidence item")
    if any(item["type"] == "mcp_approval_request" for item in evidence):
        raise RuntimeError("MCP approval is pending; browser execution is not verified")
    native = [item for item in evidence if item["type"] in NATIVE_CALL_TYPES | NATIVE_OUTPUT_TYPES]
    mcp = [item for item in evidence if item["type"] == "mcp_call"]
    if native and mcp:
        raise RuntimeError("Mixed native and MCP evidence is not a verified single browser mode")
    observations = []
    if native:
        if mode in {"toolbox-mcp", "workspace-mcp"}:
            raise RuntimeError("Native evidence does not match the configured MCP mode")
        if any(not isinstance(item.get("call_id"), str) or not item["call_id"] for item in native):
            raise RuntimeError("BAT call/output is missing its correlation ID")
        calls = [item for item in native if item["type"] in NATIVE_CALL_TYPES]
        outputs = [item for item in native if item["type"] in NATIVE_OUTPUT_TYPES]
        call_ids = {item["call_id"] for item in calls}
        output_ids = {item["call_id"] for item in outputs}
        if (len(call_ids) != len(calls) or len(output_ids) != len(outputs)
                or call_ids != output_ids):
            raise RuntimeError("BAT call/output correlation is missing, duplicated or mismatched")
        by_id = {item["call_id"]: item for item in outputs}
        for call in calls:
            result = by_id[call["call_id"]]
            if result["type"] != f"{call['type']}_output":
                raise RuntimeError("BAT call/output protocol types do not match")
            if call.get("status") != "completed" or result.get("status") != "completed":
                raise RuntimeError("BAT call/output did not complete")
            observations.append(BrowserObservation(
                call["call_id"], call["type"], checked_output(result.get("output")),
            ))
    elif mcp:
        if mode == "native-ga":
            raise RuntimeError("MCP evidence does not match the configured native mode")
        ids = set()
        for call in mcp:
            identity = call.get("id")
            if not isinstance(identity, str) or not identity or identity in ids:
                raise RuntimeError("MCP invocation ID is missing or duplicated")
            ids.add(identity)
            label, name = call.get("server_label"), call.get("name")
            if label == MCP_SERVER_LABEL:
                allowed = name == MCP_TOOL_NAME and mode in (None, "toolbox-mcp")
            elif label == WORKSPACE_MCP_LABEL:
                allowed = name in WORKSPACE_DRAFT_TOOLS and mode in (None, "workspace-mcp")
            else:
                allowed = False
            if not allowed:
                raise RuntimeError("MCP call does not target the allowlisted BAT server/tool")
            if call.get("status") != "completed" or call.get("error"):
                raise RuntimeError("MCP browser call failed or did not complete")
            output = checked_output(call.get("output"))
            tool_name = call["name"]
            session_id = _arguments(call.get("arguments", "{}")).get("browserSessionId")
            current_url = None
            if tool_name == "browser_snapshot":
                output, current_url = _snapshot_output(
                    output,
                    session_id=session_id if isinstance(session_id, str) else None,
                )
            observations.append(BrowserObservation(
                identity, "mcp_call", output, tool_name,
                session_id if isinstance(session_id, str) else None, current_url,
            ))
    if not observations:
        raise RuntimeError("Browser Automation Tool was not invoked")
    return observations


def verify_browser_outputs(evidence: list[dict], *, mode: str | None = None) -> int:
    return len(browser_observations(evidence, mode=mode))
