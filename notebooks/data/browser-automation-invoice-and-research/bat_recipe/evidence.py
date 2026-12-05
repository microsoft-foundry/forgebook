from bisect import bisect_right
from datetime import date, datetime
import json
import re
from urllib.parse import urlsplit
from pydantic import ValidationError

from .contracts import (
    Invoice, PageState, ProbeResult, SiteResult, allowed_url, parse_research_date,
    verify_page_state,
)
from .browser_evidence import browser_observations, WORKSPACE_MCP_LABEL, WORKSPACE_READ_TOOLS


NO_FINDINGS_EVIDENCE_ERROR = (
    "Empty research result URL must match the snapshot containing its limitation quote"
)
MAX_QUOTE_ELLIPSIS_GAP = 160


def output_text(evidence: list[dict]) -> str:
    return "\n".join(item.output for item in browser_observations(evidence))


def verify_probe(result: ProbeResult, evidence: list[dict], url: str, expected: str) -> None:
    if not expected:
        raise ValueError("Expected marker is required")
    if not allowed_url(result.page_url, url, exact=True):
        raise ValueError("Probe readback URL is off-scope")
    if result.marker != expected:
        raise ValueError("Probe marker does not match the hosted page")
    observations = verified_snapshots(evidence, url, exact=True)
    verify_read_only_calls(evidence)
    if result.page_url not in {item.current_url for item in observations}:
        raise ValueError("Probe URL is not the browser-observed page URL")
    if not any(expected in item.output for item in observations):
        raise ValueError("Marker appears only in the model claim, not in BAT output")
    verify_navigation_scope(evidence, url, exact=True)


def json_objects(text: str):
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char in '{"':
            try:
                value, _ = decoder.raw_decode(text[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                yield value
            elif isinstance(value, str) and "{" in value:
                yield from json_objects(value)


def nested_objects(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from nested_objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from nested_objects(item)
    elif isinstance(value, str):
        for item in json_objects(value):
            yield from nested_objects(item)


def verify_invoice_evidence(evidence: list[dict], invoice: Invoice, expected_marker: str,
                            *, form_url: str) -> PageState:
    observations = verified_snapshots(evidence, form_url, exact=True)
    verify_navigation_scope(evidence, form_url, exact=True)
    latest_state = None
    for observation in observations:
        for candidate in json_objects(observation.output):
            for value in nested_objects(candidate):
                if not {"fields", "submission_attempts", "demo_marker"} <= value.keys():
                    continue
                try:
                    state = PageState.model_validate(value)
                except ValidationError:
                    continue
                if state.demo_marker == expected_marker:
                    latest_state = state
    if latest_state is not None:
        verify_page_state(latest_state, invoice)
        return latest_state
    raise ValueError("No independently readable invoice state with the hosted marker in BAT output")


def verify_research_evidence(result: SiteResult, evidence: list[dict],
                             *, source: str | None = None) -> list[str]:
    assigned_source = source or result.url
    observations = verified_snapshots(evidence, assigned_source)
    verify_navigation_scope(evidence, source or result.url)
    verify_read_only_calls(evidence)
    if result.url not in {item.current_url for item in observations}:
        raise ValueError("Research result URL was not observed in a browser snapshot")
    ellipsis_quote_categories = []
    for finding in result.findings:
        matching_observations = [
            item for item in observations
            if item.current_url == finding.url
            and _snapshot_contains_quote(finding.evidence_quote, item.output)
        ]
        if not matching_observations:
            raise ValueError("Research finding lacks its direct-page snapshot and quote")
        if _quote_uses_ellipsis(finding.evidence_quote):
            ellipsis_quote_categories.append("finding_evidence_quote")
        if finding.published_or_updated == "date_not_verified":
            continue
        quote = finding.date_evidence_quote
        if not quote or not any(
            _snapshot_contains_quote(quote, item.output) for item in matching_observations
        ):
            raise ValueError("Research date lacks its excerpt in the same direct-page snapshot")
        if _quote_uses_ellipsis(quote):
            ellipsis_quote_categories.append("date_evidence_quote")
        published = parse_research_date(finding.published_or_updated)
        if published is None:
            raise ValueError("Research date must be a valid YYYY-MM-DD or date_not_verified")
        if published not in publication_dates(
            quote, allow_us_numeric=urlsplit(finding.url).hostname == "learn.microsoft.com"
        ):
            raise ValueError("Research date differs from the observed publication/update date")
    if not result.findings:
        quote = result.limitation_evidence_quote
        if not quote or not any(
            item.current_url == result.url and _snapshot_contains_quote(quote, item.output)
            for item in observations
        ):
            raise ValueError(NO_FINDINGS_EVIDENCE_ERROR)
        if _quote_uses_ellipsis(quote):
            ellipsis_quote_categories.append("limitation_evidence_quote")
    return ellipsis_quote_categories


def _snapshot_contains_quote(quote: str, snapshot: str) -> bool:
    normalized_quote = " ".join(quote.split())
    normalized_snapshot = " ".join(snapshot.split())
    fragments = [fragment.strip() for fragment in re.split(r"\.{3}|…", normalized_quote)]
    if len(fragments) == 1:
        return fragments[0] in normalized_snapshot
    if len(fragments) > 1 and any(len(fragment) < 4 for fragment in fragments):
        return False
    positions = []
    for index, fragment in enumerate(fragments):
        ends = []
        start = 0
        while (found := normalized_snapshot.find(fragment, start)) != -1:
            previous = bisect_right(positions, found) - 1
            if not index or (previous >= 0
                             and found - positions[previous] <= MAX_QUOTE_ELLIPSIS_GAP):
                ends.append(found + len(fragment))
            start = found + 1
        if not ends:
            return False
        positions = ends
    return True


def _quote_uses_ellipsis(quote: str) -> bool:
    return len(re.split(r"\.{3}|…", quote)) > 1


def verified_snapshots(evidence: list[dict], source: str, *, exact: bool = False):
    observations = browser_observations(evidence, mode="workspace-mcp")
    verify_workspace_sessions(evidence)
    snapshots = [item for item in observations if item.tool_name == "browser_snapshot"]
    if not snapshots:
        raise ValueError("No browser snapshot with observed location is available for verification")
    sessions = {item.session_id for item in snapshots}
    if None in sessions or len(sessions) != 1:
        raise ValueError("Browser snapshots are missing a single same-task session")
    for item in snapshots:
        if not item.current_url or not allowed_url(item.current_url, source, exact=exact):
            raise ValueError("Browser-observed page URL is missing or outside the assigned scope")
    return snapshots


def publication_dates(quote: str, *, allow_us_numeric: bool = False) -> set[date]:
    numeric = r"|[0-9]{2}/[0-9]{2}/[0-9]{4}(?![0-9/])" if allow_us_numeric else ""
    matches = re.finditer(
        r"\b(?:published|updated|released|publication\s+date|release\s+date)"
        r"\s*(?:on\s+)?[:\-]?\s*"
        r"(?:\.{3}|…)?\s*"
        r"(\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
        r"|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}" + numeric + r")\b",
        quote, re.IGNORECASE,
    )
    dates = set()
    for match in matches:
        for format in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y",
                       "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y",
                       "%m/%d/%Y"):
            try:
                dates.add(datetime.strptime(match[1], format).date())
                break
            except ValueError:
                continue
    return dates


def verify_workspace_sessions(evidence: list[dict]) -> list[str]:
    calls = [item for item in evidence
             if item.get("type") == "mcp_call" and item.get("server_label") == WORKSPACE_MCP_LABEL]
    if not calls:
        return []
    browser_observations(evidence, mode="workspace-mcp")
    created, open_sessions = set(), set()
    for call in calls:
        if call["name"] == "create_browser_session":
            ids = {
                value["browserSessionId"]
                for value in nested_objects(call["output"])
                if isinstance(value.get("browserSessionId"), str)
            }
            if "[REDACTED]" in ids:
                raise ValueError("Legacy redacted session IDs cannot establish session identity")
            if len(ids) != 1 or "" in ids or ids & created:
                raise ValueError("Created browser session is missing, ambiguous or duplicated")
            created.update(ids)
            open_sessions.update(ids)
            continue
        arguments = json.loads(call.get("arguments", "{}"))
        session = arguments.get("browserSessionId")
        if session not in open_sessions:
            raise ValueError("Browser operation does not use its open, same-task session")
        if call["name"] == "close_browser_session":
            open_sessions.remove(session)
    if not created or open_sessions:
        raise ValueError("Workspace browser session closure is not verified")
    return sorted(created)


def verify_navigation_scope(evidence: list[dict], source: str, *, exact=False) -> None:
    for call in evidence:
        if call.get("type") != "mcp_call" or call.get("name") != "browser_navigate":
            continue
        arguments = json.loads(call.get("arguments", "{}"))
        url = arguments.get("url")
        if not isinstance(url, str) or not allowed_url(url, source, exact=exact):
            raise ValueError("Actual MCP navigation left the assigned URL scope")


def verify_read_only_calls(evidence: list[dict]) -> None:
    if any(call.get("type") == "mcp_call" and call.get("server_label") == WORKSPACE_MCP_LABEL
           and call.get("name") not in WORKSPACE_READ_TOOLS for call in evidence):
        raise ValueError("Read-only browser task used a draft/write tool")
