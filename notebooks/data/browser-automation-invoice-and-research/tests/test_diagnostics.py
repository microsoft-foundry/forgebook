from contextlib import nullcontext
import asyncio
from datetime import date, timedelta
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from openai import APIError, APIStatusError
import pytest

try:  # The OpenAI SDK's transport package was renamed from httpx to httpx2.
    import httpx2 as sdk_httpx
except ImportError:
    import httpx as sdk_httpx

from scripts.render_demo import render
from scripts.summarize_run import summarize
from scripts import diagnose_bat
from scripts.diagnose_bat import require_validation_gate
from bat_recipe.browser_evidence import _snapshot_output, browser_observations
from bat_recipe.contracts import Invoice, ProbeResult, SiteResult, SOURCES
from bat_recipe.paths import ASSETS, CHECKOUT_ROOT, RECIPE_ROOT
from bat_recipe.evidence import (
    verify_invoice_evidence, verify_probe, verify_research_evidence, verify_workspace_sessions,
    verify_navigation_scope,
)
from bat_recipe.workflows import (
    draft_invoice, merge_research, normalize_research_dates, research_all, research_task,
)
from bat_recipe.runner import (
    RequestBudget, Runner, ServiceResponseError, correlation_headers, reconcile_tool_items,
    verify_browser_outputs,
    make_browser_tool, scrub,
)


def tool_items(output="observed"):
    return [
        {"id": "call-item", "type": "browser_automation_preview_call",
         "call_id": "one", "status": "completed"},
        {"id": "output-item", "type": "browser_automation_preview_call_output",
         "call_id": "one", "status": "completed", "output": output},
    ]


@pytest.mark.parametrize("output", [" ", "\n\t", None, {}, []])
def test_unsupported_outputs(output):
    with pytest.raises(RuntimeError):
        verify_browser_outputs(tool_items(output))


def test_nonempty_tool_error_is_not_success():
    with pytest.raises(RuntimeError, match="tool error"):
        verify_browser_outputs(tool_items('{"status":"error","message":"forbidden"}'))


def test_terminal_output_replaces_incomplete_stream_output():
    early = tool_items("")
    final = tool_items("actual output")
    combined = reconcile_tool_items(early, final)
    assert len(combined) == 2
    assert verify_browser_outputs(combined) == 1


def test_only_allowlisted_correlation_headers():
    result = correlation_headers({
        "X-MS-Request-ID": "id", "Authorization": "secret", "Set-Cookie": "secret"
    })
    assert result == {"x-ms-request-id": "id"}


@pytest.mark.parametrize("page,marker,evidence", [
    ("https://wrong.example/form", "expected", "Page marker: expected"),
    ("https://demo.example/form", "incorrect", "Page marker: expected"),
    ("https://demo.example/form", "expected", "No marker was observed"),
])
def test_probe_claims_without_real_readback_rejected(page, marker, evidence):
    with pytest.raises(ValueError):
        verify_probe(ProbeResult(page_url=page, marker=marker),
                     workspace_evidence(snapshots=[
                         ("https://demo.example/form", evidence),
                     ]),
                     "https://demo.example/form", "expected")


@pytest.mark.parametrize("stream", [True, False])
def test_request_parses_only_the_final_assistant_message(tmp_path, monkeypatch, stream):
    runner = fake_runner(tmp_path, monkeypatch, output="unused", stream=stream)
    view_message = "Live View: https://live.playwright.microsoft.com/#lv=private"
    final_json = '{"status":"final answer"}'
    runner.response.output.extend([
        Item({
            "id": "view-message", "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": view_message}],
        }),
        Item({
            "id": "final-message", "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": final_json}],
        }),
    ])
    runner.response.output_text = f"{view_message}\n{final_json}"

    result, _ = runner.request(
        "final-message", browser=False, stream_response=stream, input="return JSON",
    )

    assert result == {"status": "final answer"}
    response_items = (tmp_path / "final-message-response-items.json").read_text()
    assert "private" not in response_items


def test_actual_marker_readback():
    verify_probe(ProbeResult(page_url="https://demo.example/form", marker="expected"),
                 workspace_evidence(snapshots=[
                     ("https://demo.example/form", "Page marker: expected"),
                 ]),
                 "https://demo.example/form", "expected")


def test_invoice_evidence_comes_from_actual_output():
    invoice = Invoice.model_validate_json((ASSETS / "expected_invoice_result.json").read_text())
    state = {
        "fields": {key: str(value) for key, value in invoice.model_dump(mode="json").items()},
        "submission_attempts": 0, "demo_marker": "unique",
    }
    evidence = workspace_evidence(snapshots=[
        ("https://demo.example/form", json.dumps(state)),
    ])
    observed = verify_invoice_evidence(
        evidence, invoice, "unique", form_url="https://demo.example/form",
    )
    assert observed.demo_marker == "unique"
    with pytest.raises(ValueError, match="independently"):
        verify_invoice_evidence(
            workspace_evidence(snapshots=[
                ("https://demo.example/form", "Agent claims form was filled"),
            ]),
            invoice, "unique", form_url="https://demo.example/form",
        )


def test_marker_is_rendered_without_modifying_source(tmp_path):
    marker = render(tmp_path)
    assert len(marker) == 32
    assert marker in (tmp_path / "invoice-entry.html").read_text()
    with pytest.raises(FileExistsError):
        render(tmp_path)


class Item:
    def __init__(self, data):
        self.data = data
        for key, value in data.items():
            setattr(self, key, value)

    def model_dump(self, **kwargs):
        return self.data


def fake_runner(tmp_path, monkeypatch, *, output, stream):
    monkeypatch.setenv("LIVE_APPROVED", "1")
    runner = Runner.__new__(Runner)
    runner.artifacts = tmp_path
    runner.model = "test-model"
    runner.agent = SimpleNamespace(name="test-agent", version="1")
    runner.budget = RequestBudget(tmp_path / "ledger.jsonl")
    runner.log_lock = threading.Lock()
    response = SimpleNamespace(
        id="response-one", status="completed", usage=None,
        output=[Item(item) for item in tool_items(output)] + [Item({
            "id": "default-message", "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": '{"marker":"actual"}'}],
        })],
        output_text='{"marker":"actual"}',
    )
    runner.response = response
    parsed = (nullcontext([SimpleNamespace(type="response.completed", response=response)])
              if stream else response)
    raw = SimpleNamespace(headers={"x-request-id": "correlation", "Authorization": "secret"},
                          parse=lambda: parsed)
    create = Mock(return_value=raw)
    runner.openai = SimpleNamespace(
        responses=SimpleNamespace(with_raw_response=SimpleNamespace(create=create))
    )
    return runner


def test_non_stream_failure_records_response_and_counts(tmp_path, monkeypatch):
    runner = fake_runner(tmp_path, monkeypatch, output="", stream=False)
    with pytest.raises(RuntimeError, match="empty"):
        runner.request("probe", browser=True, stream_response=False, input="read")
    record = json.loads((tmp_path / "run-log.jsonl").read_text())
    assert record["response_id"] == "response-one"
    assert record["browser_calls"] == 1
    assert record["request_delivery_status"] == "response_received"
    assert record["service_response_status"] == "completed"
    assert record["tool_protocol_validation_status"] == "failed"
    assert record["exception_type"] == "RuntimeError"
    assert record["exception_message"]
    assert record["exception_traceback"]
    assert record["correlation_headers"] == {"x-request-id": "correlation"}
    summary = summarize(tmp_path)
    assert summary["usage_visible_in_top_level_responses"]["requests_without_usage"] == 1
    assert summary["usage_visible_in_top_level_responses"][
        "known_usage_model_cost_estimate_usd"
    ] is None
    assert summary["browser_cases"][0]["status"] == "inconclusive"
    assert summary["browser_cases"][0]["request_delivery_status"] == "response_received"
    assert summary["browser_cases"][0]["service_response_status"] == "completed"
    assert summary["browser_cases"][0]["tool_protocol_validation_status"] == "failed"


@pytest.mark.parametrize("kind", ["runtime", "api", "api_large", "http"])
def test_persisted_error_fields_redact_context_and_bound_messages(tmp_path, monkeypatch, kind):
    runner = fake_runner(tmp_path, monkeypatch, output="unused", stream=True)
    marker = "synthetic-marker-123"
    session = "synthetic-session-456"
    view_url = "https://viewer.example/private/789"
    password = "synthetic-password-012"
    runner.expected_marker = marker
    message = (
        f"Browser failed marker={marker} session={session}\n"
        f"View: {view_url}\npassword={password}\n" + ("detail " * 1200)
    )
    body = {"error": {
        "code": f"error-{marker}", "detail": f"{session} {view_url} {marker}",
    }}
    if kind == "api_large":
        body["error"]["extra"] = "x" * 8000
    request = sdk_httpx.Request("POST", "https://example.invalid/v1/responses")
    if kind == "runtime":
        error = RuntimeError(message)
    elif kind in {"api", "api_large"}:
        error = APIError(message, request=request, body=body)
    else:
        response = sdk_httpx.Response(
            503, headers={"x-request-id": "correlation"}, request=request,
        )
        error = APIStatusError(message, response=response, body=body)

    def events():
        yield SimpleNamespace(type="response.output_item.done", item=Item({
            "id": "create", "type": "mcp_call", "server_label": "bat_workspace",
            "name": "create_browser_session", "status": "completed", "arguments": "{}",
            "output": json.dumps({"structuredContent": {
                "browserSessionId": session, "liveViewUrl": view_url,
            }}),
        }))
        raise error

    runner.openai.responses.with_raw_response.create.return_value.parse = (
        lambda: nullcontext(events())
    )
    with pytest.raises(type(error)):
        runner.request("probe", browser=True, input="read")

    log = (tmp_path / "run-log.jsonl").read_text()
    record = json.loads(log)
    for secret in (marker, session, view_url, password):
        assert secret not in log
    assert "Browser failed" in record["exception_message"]
    assert len(record["exception_message"]) <= 1015
    assert len(record["exception_traceback"]) <= 6015
    if kind == "runtime":
        assert record["verification_error"] == record["exception_message"]
    else:
        assert len(record["service_error_message"]) <= 1015
    if kind == "api":
        assert "[REDACTED]" in record["service_error_body"]["error"]["detail"]
    if kind == "api_large":
        assert record["service_error_body"]["truncated"] is True


def test_stream_terminal_only_tool_results_are_captured(tmp_path, monkeypatch):
    runner = fake_runner(tmp_path, monkeypatch, output="actual", stream=True)
    result, evidence = runner.request("probe", browser=True, input="read")
    assert result["marker"] == "actual"
    assert len(evidence) == 2


@pytest.mark.parametrize("response", [
    {"id": "response-mapping"},
    SimpleNamespace(id="response-model"),
])
def test_stream_accepts_mapping_and_sdk_response_shapes(response):
    runner = Runner.__new__(Runner)
    record, calls = {}, []
    events = [
        SimpleNamespace(type="response.created", response=response),
        SimpleNamespace(type="response.completed", response=SimpleNamespace(status="completed")),
    ]
    assert runner.consume_stream(events, record, calls).status == "completed"
    assert record["response_id"] == (
        response["id"] if isinstance(response, dict) else response.id
    )


@pytest.mark.parametrize("response", [{}, SimpleNamespace(id=None), {"id": ""}])
def test_stream_rejects_missing_response_id(response):
    runner = Runner.__new__(Runner)
    with pytest.raises(ValueError, match="no response id"):
        runner.consume_stream(
            [SimpleNamespace(type="response.created", response=response)], {}, [],
        )


def test_partial_evidence_survives_stream_error(tmp_path):
    runner = Runner.__new__(Runner)
    calls = []
    record = {"case_id": "test", "browser_calls": 0}
    events = [
        SimpleNamespace(type="response.output_item.done", item=Item(tool_items()[0])),
        SimpleNamespace(type="response.incomplete", response=SimpleNamespace(
            incomplete_details=SimpleNamespace(reason="content_filter"), usage=None,
        )),
    ]
    with pytest.raises(ServiceResponseError):
        runner.consume_stream(events, record, calls)
    assert record["browser_calls"] == 1
    assert record["request_delivery_status"] == "response_received"
    assert record["service_response_status"] == "incomplete"
    assert calls[0]["call_id"] == "one"


@pytest.mark.parametrize("evidence", [
    [None], [{}], tool_items() + [tool_items()[1]],
    tool_items() + [{**tool_items()[1], "call_id": "orphan"}],
])
def test_malformed_and_orphaned_evidence_rejected(evidence):
    with pytest.raises(RuntimeError):
        verify_browser_outputs(evidence)


def test_missing_marker_stops_before_invoice_call():
    invoice = Invoice.model_validate_json((ASSETS / "expected_invoice_result.json").read_text())
    runner = Mock(form_url="https://demo.example/form", expected_marker=None)
    with pytest.raises(ValueError, match="marker"):
        draft_invoice(runner, "draft", invoice)
    runner.browser_task.assert_not_called()


def test_research_claim_requires_actual_quote_and_url():
    result = SiteResult.model_validate({
        "site": "Learn", "url": "https://learn.microsoft.com/azure/foundry/",
        "findings": [{
            "title": "Synthetic change", "published_or_updated": "date_not_verified",
            "url": "https://learn.microsoft.com/azure/foundry/example",
            "observed_change": "Observed change", "why_it_matters": "Reason",
            "evidence_quote": "Quoted page text",
            "date_evidence_quote": None,
        }],
        "limitations": ["Date unverified"],
    })
    with pytest.raises(ValueError, match="direct-page snapshot"):
        verify_research_evidence(result, workspace_evidence(snapshots=[
            (SOURCES[0], "Source index links to example and says Quoted page text"),
        ]), source=SOURCES[0])
    verify_research_evidence(result, workspace_evidence(snapshots=[
        (SOURCES[0], "Source index"),
        (SOURCES[0] + "example", "Quoted page text"),
    ]), source=SOURCES[0])


def test_research_quote_matches_wrapped_or_explicitly_elided_snapshot_text(dated_research):
    finding = dated_research.findings[0]
    finding.evidence_quote = "Quoted...page text"
    finding.published_or_updated = "date_not_verified"
    finding.date_evidence_quote = None
    dated_research.limitations = ["Publication date not verified."]

    verify_research_evidence(dated_research, workspace_evidence(snapshots=[
        (dated_research.url, "Research index"),
        (finding.url, "Quoted\npage text"),
    ]), source=SOURCES[0])


@pytest.mark.parametrize(("gap", "accepted"), [(160, True), (161, False)])
def test_research_quote_ellipsis_gap_is_bounded(dated_research, gap, accepted):
    finding = dated_research.findings[0]
    finding.evidence_quote = "Quoted...page text"
    finding.published_or_updated = "date_not_verified"
    finding.date_evidence_quote = None
    dated_research.limitations = ["Publication date not verified."]
    unrelated = (" unrelated passage" * (gap // 18 + 1))[:gap]
    evidence = workspace_evidence(snapshots=[
        (dated_research.url, "Research index"),
        (finding.url, "Quoted" + unrelated + "page text"),
    ])

    if accepted:
        verify_research_evidence(dated_research, evidence, source=SOURCES[0])
    else:
        with pytest.raises(ValueError, match="direct-page snapshot"):
            verify_research_evidence(dated_research, evidence, source=SOURCES[0])


@pytest.mark.parametrize(("quote", "snapshot"), [
    ("Quoted...page text", "Quoted" + ("x" * 161) + "Quoted page text"),
    ("Quoted...middle...page text",
     "Quoted middle" + ("x" * 151) + "middle" + ("z" * 10) + "page text"),
])
def test_research_quote_uses_a_nearby_repeated_fragment(dated_research, quote, snapshot):
    finding = dated_research.findings[0]
    finding.evidence_quote = quote
    finding.published_or_updated = "date_not_verified"
    finding.date_evidence_quote = None
    dated_research.limitations = ["Publication date not verified."]

    verify_research_evidence(dated_research, workspace_evidence(snapshots=[
        (dated_research.url, "Research index"),
        (finding.url, snapshot),
    ]), source=SOURCES[0])


def test_research_quote_rejects_unobserved_elision(dated_research):
    finding = dated_research.findings[0]
    finding.evidence_quote = "Quoted...invented...page text"
    finding.published_or_updated = "date_not_verified"
    finding.date_evidence_quote = None
    dated_research.limitations = ["Publication date not verified."]

    with pytest.raises(ValueError, match="direct-page snapshot"):
        verify_research_evidence(dated_research, workspace_evidence(snapshots=[
            (dated_research.url, "Research index"),
            (finding.url, "Quoted page text"),
        ]), source=SOURCES[0])


def test_ellipsized_table_date_is_verified_and_recorded(dated_research):
    finding = dated_research.findings[0]
    finding.date_evidence_quote = "Released ... 2026-09-15 (preview)"
    evidence = workspace_evidence(snapshots=[
        (SOURCES[0], "Research index"),
        (finding.url, "Quoted page text\nReleased\nVersion 3.2\n2026-09-15 (preview)"),
    ])

    categories = verify_research_evidence(dated_research, evidence, source=SOURCES[0])

    assert categories == ["date_evidence_quote"]


def test_verified_research_records_ellipsis_quote_categories(dated_research):
    finding = dated_research.findings[0]
    finding.evidence_quote = "Quoted...page text"
    finding.date_evidence_quote = "Released ... 2026-09-15"
    categories = verify_research_evidence(dated_research, workspace_evidence(snapshots=[
        (SOURCES[0], "Research index"),
        (finding.url, "Quoted page text\nReleased date 2026-09-15"),
    ]), source=SOURCES[0])

    assert categories == ["finding_evidence_quote", "date_evidence_quote"]


def test_no_findings_records_ellipsized_limitation_category():
    result = SiteResult(
        site="Learn", url=SOURCES[0], findings=[],
        limitations=["No supported change was found."],
        limitation_evidence_quote="No matching ... updates are listed",
    )
    categories = verify_research_evidence(result, workspace_evidence(snapshots=[
        (SOURCES[0], "No matching recent updates are listed"),
    ]), source=SOURCES[0])

    assert categories == ["limitation_evidence_quote"]


@pytest.fixture
def dated_research():
    return SiteResult.model_validate({
        "site": "Learn", "url": SOURCES[0], "limitations": [],
        "findings": [{
            "title": "Synthetic change", "published_or_updated": "2026-09-15",
            "url": SOURCES[0] + "example", "observed_change": "Observed change",
            "why_it_matters": "Reason", "evidence_quote": "Quoted page text",
            "date_evidence_quote": "Updated: 2026-09-15",
        }],
    })


@pytest.mark.parametrize("statement", [
    "Updated: 2026-09-15", "Last updated on September 15, 2026",
    "Published 15 Sep 2026", "Released: Sep 15 2026",
])
def test_research_date_is_supported_by_direct_page_excerpt(dated_research, statement):
    finding = dated_research.findings[0]
    finding.date_evidence_quote = statement
    verify_research_evidence(dated_research, workspace_evidence(snapshots=[
        (SOURCES[0], "Research index"),
        (finding.url, f"{finding.evidence_quote}\n{statement}"),
    ]), source=SOURCES[0])


def test_learn_labeled_numeric_date_is_supported(dated_research):
    finding = dated_research.findings[0]
    finding.date_evidence_quote = "Last updated on 09/15/2026"
    verify_research_evidence(dated_research, workspace_evidence(snapshots=[
        (SOURCES[0], "Research index"),
        (finding.url, f"{finding.evidence_quote}\n{finding.date_evidence_quote}"),
    ]), source=SOURCES[0])


@pytest.mark.parametrize("statement", [
    "Updated: 09/31/2026", "Updated: 9/15/2026", "Updated: 09/15/2026/01",
    "Conference starts 09/15/2026",
])
def test_learn_rejects_invalid_or_unlabeled_numeric_date(dated_research, statement):
    finding = dated_research.findings[0]
    finding.date_evidence_quote = statement
    with pytest.raises(ValueError, match="Research date"):
        verify_research_evidence(dated_research, workspace_evidence(snapshots=[
            (SOURCES[0], "Research index"),
            (finding.url, f"{finding.evidence_quote}\n{statement}"),
        ]), source=SOURCES[0])


@pytest.mark.parametrize("source", [SOURCES[1], SOURCES[2]])
def test_numeric_date_is_not_accepted_for_other_sources(dated_research, source):
    dated_research.url = source
    finding = dated_research.findings[0]
    finding.url = source + "example"
    finding.date_evidence_quote = "Updated: 09/15/2026"
    with pytest.raises(ValueError, match="Research date"):
        verify_research_evidence(dated_research, workspace_evidence(snapshots=[
            (source, "Research index"),
            (finding.url, f"{finding.evidence_quote}\n{finding.date_evidence_quote}"),
        ]), source=source)


@pytest.mark.parametrize("value", [
    "November 2026", "2026-02-30", "20260915", "2026-9-15", "",
])
def test_invalid_model_dates_become_explicitly_unverified(dated_research, value):
    dated_research.findings[0].published_or_updated = value
    normalized = normalize_research_dates(dated_research)
    assert normalized.findings[0].published_or_updated == "date_not_verified"
    assert normalized.findings[0].date_evidence_quote is None
    assert any("not verified" in item for item in normalized.limitations)
    assert dated_research.findings[0].published_or_updated == value
    assert dated_research.findings[0].date_evidence_quote == "Updated: 2026-09-15"


@pytest.mark.parametrize("statement,observed", [
    (None, ""),
    ("Updated: 2026-09-15", ""),
    ("Updated: 2026-09-14", "Updated: 2026-09-14"),
    ("Conference starts 2026-09-15", "Conference starts 2026-09-15"),
    ("Updated: 2026-02-30", "Updated: 2026-02-30"),
])
def test_research_rejects_unsupported_date_claims(dated_research, statement, observed):
    finding = dated_research.findings[0]
    finding.date_evidence_quote = statement
    with pytest.raises(ValueError, match="Research date"):
        verify_research_evidence(dated_research, workspace_evidence(snapshots=[
            (SOURCES[0], "Research index"),
            (finding.url, f"{finding.evidence_quote}\n{observed}"),
        ]), source=SOURCES[0])


def test_research_date_from_another_observation_is_not_source_proof(dated_research):
    finding = dated_research.findings[0]
    evidence = workspace_evidence(snapshots=[
        (SOURCES[0], "Research index\nUpdated: 2026-09-15"),
        (finding.url, finding.evidence_quote),
        (SOURCES[0] + "other", "Updated: 2026-09-15"),
    ])
    with pytest.raises(ValueError, match="same direct-page snapshot"):
        verify_research_evidence(dated_research, evidence, source=SOURCES[0])


def test_empty_research_requires_source_quote_and_observed_url():
    result = SiteResult(
        site="Learn", url=SOURCES[0], findings=[],
        limitations=["No supported change was found."],
        limitation_evidence_quote="No matching updates are listed on this page.",
    )
    with pytest.raises(ValueError, match="limitation quote"):
        verify_research_evidence(result, workspace_evidence(snapshots=[
            (SOURCES[0], "A different page statement."),
        ]), source=SOURCES[0])
    verify_research_evidence(result, workspace_evidence(snapshots=[
        (SOURCES[0], "No matching updates are listed on this page."),
    ]), source=SOURCES[0])


def test_empty_research_quote_must_be_on_reported_page():
    source = SOURCES[2]
    page = source + "example-repository"
    result = SiteResult(
        site="GitHub", url=source, findings=[],
        limitations=["No supported change was found."],
        limitation_evidence_quote="No releases were listed.",
    )
    evidence = workspace_evidence(snapshots=[
        (source, "Organization index"),
        (page, "No releases were listed."),
    ])
    with pytest.raises(ValueError, match="URL must match.*limitation quote"):
        verify_research_evidence(result, evidence, source=source)
    result.url = page
    verify_research_evidence(result, evidence, source=source)


def test_research_all_identifies_wrong_page_without_exposing_other_details():
    def browser_task(case, task, model):
        index = int(case.rsplit("-", 1)[1])
        source = SOURCES[index]
        result = SiteResult(
            site=source, url=source, findings=[],
            limitations=["No supported change was found."],
            limitation_evidence_quote="No releases were listed.",
        )
        snapshots = [(source, "No releases were listed.")]
        if index == 2:
            snapshots = [
                (source, "Organization index"),
                (source + "example-repository", "No releases were listed."),
            ]
        return result, workspace_evidence(snapshots=snapshots)

    runner = SimpleNamespace(browser_task=browser_task, write=Mock())
    with pytest.raises(RuntimeError, match=r"research-2: .*URL must match.*limitation quote"):
        asyncio.run(research_all(runner, date(2025, 1, 1)))


def test_research_prompt_binds_no_findings_quote_to_result_url():
    prompt = research_task(SOURCES[2], date(2025, 1, 1))
    assert "url to the browser-observed URL of the exact snapshot" in prompt
    assert "MM/DD/YYYY" not in prompt
    assert "MM/DD/YYYY" in research_task(SOURCES[0], date(2025, 1, 1))


def test_snapshot_url_cannot_be_inferred_from_page_text_or_navigation():
    evidence = workspace_evidence(snapshots=[
        ("https://demo.example/redirected", "https://demo.example/form expected"),
    ], navigations=["https://demo.example/form"])
    with pytest.raises(ValueError, match="outside the assigned scope"):
        verify_probe(
            ProbeResult(page_url="https://demo.example/form", marker="expected"),
            evidence, "https://demo.example/form", "expected",
        )


def test_snapshot_requires_structured_browser_observed_url():
    evidence = workspace_evidence(snapshots=[
        ("", "Page URL: https://demo.example/form expected"),
    ])
    with pytest.raises(ValueError, match="outside the assigned scope"):
        verify_probe(
            ProbeResult(page_url="https://demo.example/form", marker="expected"),
            evidence, "https://demo.example/form", "expected",
        )


def test_invoice_snapshot_on_redirected_page_cannot_verify_form():
    invoice = Invoice.model_validate_json((ASSETS / "expected_invoice_result.json").read_text())
    state = {
        "fields": {key: str(value) for key, value in invoice.model_dump(mode="json").items()},
        "submission_attempts": 0, "demo_marker": "unique",
    }
    with pytest.raises(ValueError, match="outside the assigned scope"):
        verify_invoice_evidence(
            workspace_evidence(snapshots=[
                ("https://demo.example/elsewhere", json.dumps(state)),
            ]),
            invoice, "unique", form_url="https://demo.example/form",
        )


def test_invoice_state_without_structured_observed_url_is_rejected():
    invoice = Invoice.model_validate_json((ASSETS / "expected_invoice_result.json").read_text())
    state = {
        "fields": {key: str(value) for key, value in invoice.model_dump(mode="json").items()},
        "submission_attempts": 0, "demo_marker": "unique",
    }
    with pytest.raises(ValueError, match="outside the assigned scope"):
        verify_invoice_evidence(
            workspace_evidence(snapshots=[("", json.dumps(state))]),
            invoice, "unique", form_url="https://demo.example/form",
        )


def test_snapshots_from_different_sessions_cannot_be_combined():
    evidence = workspace_evidence(snapshots=[
        ("https://demo.example/form", "Page marker: expected"),
        ("https://demo.example/form", "Second snapshot"),
    ])
    evidence[3]["arguments"] = '{"browserSessionId":"another-session"}'
    with pytest.raises(ValueError, match="same-task"):
        verify_probe(
            ProbeResult(page_url="https://demo.example/form", marker="expected"),
            evidence, "https://demo.example/form", "expected",
        )


def test_undated_research_is_not_logged_as_verified_in_window():
    def browser_task(case, task, model):
        source = SOURCES[int(case.rsplit("-", 1)[1])]
        url = source + "example"
        result = SiteResult.model_validate({
            "site": source, "url": source,
            "findings": [{
                "title": "Change", "published_or_updated": "date_not_verified",
                "url": url, "observed_change": "Observed", "why_it_matters": "Reason",
                "evidence_quote": "Quoted text", "date_evidence_quote": None,
            }],
            "limitations": ["Date is not verified as an in-window change."],
        })
        return result, workspace_evidence(snapshots=[
            (source, "Source page"),
            (url, "Quoted text"),
        ])

    runner = SimpleNamespace(browser_task=browser_task, write=Mock())
    results = asyncio.run(research_all(runner, date(2026, 9, 1)))
    assert len(results) == 3
    for call in runner.write.call_args_list:
        if not call.args[0].endswith("-verification"):
            continue
        proof = call.args[1]
        assert proof["status"] == "no_verified_findings"
        assert proof["publication_dates_verified"] is False
        assert proof["limitations"]


def test_three_source_research_and_synthesis_preserves_verified_results():
    since = date(2025, 1, 1)
    raw_results = [
        SiteResult.model_validate({
            "site": "Learn", "url": SOURCES[0], "limitations": [],
            "findings": [{
                "title": "Learn change", "published_or_updated": "2025-03-19",
                "url": SOURCES[0] + "example", "observed_change": "A change",
                "why_it_matters": "Reason", "evidence_quote": "Learn feature ... text",
                "date_evidence_quote": "Last updated ... 03/19/2025",
            }],
        }),
        SiteResult.model_validate({
            "site": "Updates", "url": SOURCES[1], "limitations": [],
            "findings": [{
                "title": "Update", "published_or_updated": "October 2025",
                "url": SOURCES[1] + "example", "observed_change": "An update",
                "why_it_matters": "Reason", "evidence_quote": "Update feature text",
                "date_evidence_quote": "Updated: October 2025",
            }],
        }),
        SiteResult(
            site="GitHub", url=SOURCES[2] + "example-repository", findings=[],
            limitations=["No supported change was found."],
            limitation_evidence_quote="No releases were listed.",
        ),
    ]
    snapshots = [
        [(SOURCES[0], "Index"), (SOURCES[0] + "example",
                                 "Learn feature update text\nLast updated on 03/19/2025")],
        [(SOURCES[1], "Index"), (SOURCES[1] + "example",
                                 "Update feature text\nUpdated: October 2025")],
        [(SOURCES[2], "Index"), (SOURCES[2] + "example-repository",
                                 "No releases were listed.")],
    ]
    runner = SimpleNamespace(write=Mock(), request=Mock())

    def browser_task(case, task, model):
        index = int(case.rsplit("-", 1)[1])
        runner.write(case, raw_results[index].model_dump(mode="json"))
        return raw_results[index], workspace_evidence(snapshots=snapshots[index])

    runner.browser_task = browser_task
    results = asyncio.run(research_all(runner, since))
    assert results[0].findings[0].published_or_updated == "2025-03-19"
    assert results[1].findings[0].published_or_updated == "date_not_verified"
    assert results[1].findings[0].date_evidence_quote is None
    assert results[1].limitations
    assert raw_results[1].findings[0].published_or_updated == "October 2025"
    artifacts = {call.args[0]: call.args[1] for call in runner.write.call_args_list}
    assert artifacts["research-1"]["findings"][0]["published_or_updated"] == "October 2025"
    assert artifacts["research-1-verified-result"]["findings"][0]["published_or_updated"] == (
        "date_not_verified"
    )
    assert artifacts["research-1-verification"]["status"] == "no_verified_findings"
    assert artifacts["research-0-verification"]["ellipsis_quote_categories"] == [
        "finding_evidence_quote", "date_evidence_quote",
    ]

    runner.request.return_value = ({
        "research_topic": "Synthetic test", "research_window_start": since.isoformat(),
        "sources": [result.model_dump(mode="json") for result in results],
        "cross_site_summary": [], "limitations": results[1].limitations,
    }, [])
    report = merge_research(runner, results, since)
    assert report.sources == results
    assert report.research_window_start == since
    synthesis_input = runner.request.call_args.kwargs["input"].split("\n", 1)[1]
    assert json.loads(synthesis_input) == [result.model_dump(mode="json") for result in results]


@pytest.mark.parametrize("start", [
    None, "not-a-date", "20260901", (date.today() + timedelta(days=1)).isoformat(),
])
def test_invalid_research_configuration_precedes_all_validation_work(monkeypatch, start):
    if start is None:
        monkeypatch.delenv("RESEARCH_WINDOW_START", raising=False)
    else:
        monkeypatch.setenv("RESEARCH_WINDOW_START", start)
    runner = Mock()
    with pytest.raises(ValueError, match="RESEARCH_WINDOW_START"):
        diagnose_bat.validate(runner)
    assert runner.mock_calls == []

    monkeypatch.setenv("LIVE_APPROVED", "1")
    monkeypatch.setattr("dotenv.load_dotenv", Mock())
    constructor = Mock()
    monkeypatch.setattr(diagnose_bat, "Runner", constructor)
    with pytest.raises(ValueError, match="RESEARCH_WINDOW_START"):
        diagnose_bat.main(["validate"])
    constructor.assert_not_called()


def test_marker_probe_does_not_require_a_research_window(monkeypatch):
    monkeypatch.setenv("LIVE_APPROVED", "1")
    monkeypatch.setenv("RESEARCH_WINDOW_START", "not-a-date")
    monkeypatch.setattr("dotenv.load_dotenv", Mock())
    runner = Mock()
    monkeypatch.setattr(diagnose_bat, "Runner", Mock(return_value=runner))
    probe = Mock()
    monkeypatch.setattr(diagnose_bat, "probe", probe)
    diagnose_bat.main(["probe"])
    probe.assert_called_once_with(runner, False)
    runner.create_agent.assert_called_once_with(draft=False)
    runner.close.assert_called_once()


def test_today_is_a_valid_window_start_before_the_marker_gate(monkeypatch):
    monkeypatch.setenv("RESEARCH_WINDOW_START", date.today().isoformat())
    gate = Mock(side_effect=RuntimeError("Synthetic gate is not ready"))
    monkeypatch.setattr(diagnose_bat, "require_validation_gate", gate)
    runner = Mock()
    with pytest.raises(RuntimeError, match="Synthetic gate"):
        diagnose_bat.validate(runner)
    gate.assert_called_once_with(runner)
    assert runner.mock_calls == []


@pytest.fixture
def runner_clients(monkeypatch, tmp_path):
    for key, value in {
        "PROJECT_ENDPOINT": "https://example.services.ai.azure.com/api/projects/example",
        "MODEL_DEPLOYMENT": "test-model",
        "BROWSER_CONNECTION_ID": "/subscriptions/example/connections/browser",
        "DEMO_FORM_URL": "https://demo.example/form",
        "DEMO_EXPECTED_MARKER": "synthetic-marker",
        "BROWSER_MODE": "workspace-mcp",
        "BROWSER_WORKSPACE_MCP_URL": (
            "https://eastus.mcp.playwright.microsoft.com/playwrightworkspaces/"
            "00000000-0000-0000-0000-000000000000/mcp"
        ),
        "AZURE_SUBSCRIPTION_ID": "00000000-0000-0000-0000-000000000000",
        "ARTIFACT_DIR": str(tmp_path / "external-artifacts"),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("bat_recipe.runner.load_dotenv", Mock())
    project, credential = Mock(), Mock()
    monkeypatch.setattr("bat_recipe.runner.AIProjectClient", project)
    monkeypatch.setattr("bat_recipe.runner.AzureCliCredential", credential)
    return project, credential


@pytest.mark.parametrize("directory", [
    str(CHECKOUT_ROOT), str(RECIPE_ROOT), str(RECIPE_ROOT / "artifacts"), "",
])
def test_runner_rejects_source_artifacts_before_writes_or_clients(
    monkeypatch, runner_clients, directory,
):
    monkeypatch.setenv("ARTIFACT_DIR", directory)
    mkdir = Mock()
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(ValueError, match="ARTIFACT_DIR.*outside"):
        Runner()
    mkdir.assert_not_called()
    for client in runner_clients:
        client.assert_not_called()


def test_runner_accepts_an_external_artifact_directory(runner_clients, tmp_path):
    runner = Runner()
    assert runner.artifacts == (tmp_path / "external-artifacts").resolve()
    assert runner.artifacts.is_dir()
    for client in runner_clients:
        client.assert_called_once()


def mcp_items(**overrides):
    return [{
        "id": "mcp-one", "type": "mcp_call", "server_label": "bat_toolbox",
        "name": "browser_automation", "status": "completed", "error": None,
        "output": "https://demo.example/form marker: expected", **overrides,
    }]


def test_ga_tool_serialization():
    tool = make_browser_tool("native-ga", "connection").as_dict()
    assert tool["type"] == "browser_automation"
    assert "browser_automation_preview" not in tool
    assert tool["browser_automation"]["connection"]["project_connection_id"] == "connection"


def test_mcp_tool_is_allowlisted():
    tool = make_browser_tool("toolbox-mcp", "inner", "https://project/toolbox", "outer").as_dict()
    assert tool["allowed_tools"] == ["browser_automation"]
    assert tool["project_connection_id"] == "outer"


def test_ga_evidence_pair():
    evidence = tool_items("observed")
    for item in evidence:
        item["type"] = item["type"].replace("_preview", "")
    assert verify_browser_outputs(evidence, mode="native-ga") == 1


def test_mcp_evidence_is_not_fabricated_native_output():
    evidence = mcp_items()
    assert verify_browser_outputs(evidence, mode="toolbox-mcp") == 1
    with pytest.raises((RuntimeError, ValueError)):
        verify_probe(ProbeResult(page_url="https://demo.example/form", marker="expected"),
                     evidence, "https://demo.example/form", "expected")
    assert evidence[0]["type"] == "mcp_call"


@pytest.mark.parametrize("change", [
    {"server_label": "other"}, {"name": "unrelated"},
    {"status": "in_progress"}, {"error": {"code": "forbidden"}},
    {"output": ""}, {"output": '{"isError":true}'}, {"id": None},
])
def test_invalid_mcp_results(change):
    with pytest.raises(RuntimeError):
        verify_browser_outputs(mcp_items(**change))


def test_mcp_discovery_and_approval_are_not_browser_proof():
    for kind in ("mcp_list_tools", "mcp_approval_request"):
        with pytest.raises(RuntimeError):
            verify_browser_outputs([{"type": kind, "id": "metadata"}])


def test_mode_mismatch_rejected():
    with pytest.raises(RuntimeError, match="configured"):
        verify_browser_outputs(mcp_items(), mode="native-ga")


def test_authorization_headers_redacted():
    result = scrub({"authorization": "opaque-token", "headers": {
        "Authorization": "opaque-token", "Cookie": "session-secret", "x-request-id": "trace",
    }})
    assert result["authorization"] == "[REDACTED]"
    assert result["headers"]["Authorization"] == "[REDACTED]"
    assert result["headers"]["Cookie"] == "[REDACTED]"
    assert result["headers"]["x-request-id"] == "trace"


def test_marker_without_actual_url_rejected():
    with pytest.raises(ValueError, match="assigned scope"):
        verify_probe(ProbeResult(page_url="https://demo.example/form", marker="expected"),
                     workspace_evidence(snapshots=[
                         ("", "Page marker: expected"),
                     ]),
                     "https://demo.example/form", "expected")


def test_stale_gate_rejected_before_validation(tmp_path):
    (tmp_path / "diagnostic-gate.json").write_text(json.dumps({
        "status": "passed", "context": {"mode": "old"},
    }))
    runner = SimpleNamespace(artifacts=tmp_path, verification_context=lambda: {"mode": "new"})
    with pytest.raises(RuntimeError, match="different"):
        require_validation_gate(runner)


def workspace_evidence(*, close=True, snapshots=None, navigations=None):
    if snapshots is None:
        snapshots = [("https://demo.example/form", "https://demo.example/form expected")]
    if navigations is None:
        navigations = (
            ["https://demo.example/form"]
            if any(url == "https://demo.example/form" for url, _ in snapshots) else []
        )
    return workspace_snapshots(
        snapshots, close=close, navigations=navigations,
    )


def workspace_snapshots(snapshots, *, close=True, navigations=()):
    items = []
    items.append({
        **mcp_items()[0], "id": "create", "server_label": "bat_workspace",
        "name": "create_browser_session", "output": '{"browserSessionId":"session-one"}',
        "arguments": "{}",
    })
    for index, url in enumerate(navigations):
        items.append({
            **mcp_items()[0], "id": f"navigate-{index}", "server_label": "bat_workspace",
            "name": "browser_navigate", "output": '{"ok":true}',
            "arguments": json.dumps({"browserSessionId": "session-one", "url": url}),
        })
    for index, (url, text) in enumerate(snapshots):
        items.append({
            **mcp_items()[0], "id": f"snapshot-{index}", "server_label": "bat_workspace",
            "name": "browser_snapshot",
            "output": json.dumps({
                "content": [{"type": "text", "text": text}],
                "structuredContent": {"current_url": url},
            }),
            "arguments": '{"browserSessionId":"session-one"}',
        })
    if close:
        items.append({
            **mcp_items()[0], "id": "close", "server_label": "bat_workspace",
            "name": "close_browser_session", "output": '{"closed":true}',
            "arguments": '{"browserSessionId":"session-one"}',
        })
    return items


def test_workspace_mcp_only_allows_read_tools_for_probe():
    tool = make_browser_tool("workspace-mcp", "connection",
                             workspace_url="https://eastus.mcp.playwright.microsoft.com/test").as_dict()
    assert "browser_fill_form" not in tool["allowed_tools"]
    assert "browser_click" not in tool["allowed_tools"]
    assert "browser_evaluate" not in tool["allowed_tools"]
    draft = make_browser_tool("workspace-mcp", "connection",
                              workspace_url="https://eastus.mcp.playwright.microsoft.com/test",
                              draft=True).as_dict()
    assert "browser_fill_form" in draft["allowed_tools"]


def test_workspace_snapshot_reads_appended_url_for_same_session():
    snapshot = (
        '- generic [active] [ref=e1]:\n'
        '  - generic [ref=e2]: "{ \\"url\\": \\"https://page.example/fake\\" }"'
    )
    output = snapshot + '\n' + json.dumps({
        "structuredResponse": {
            "browserSessionId": "session-one",
            "toolName": "browser_snapshot",
            "correlationId": "correlation-one",
            "result": {
                "url": "https://demo.example/form",
                "title": "Synthetic demo",
                "truncated": False,
            },
        },
    })

    observation = browser_observations([{
        "type": "mcp_call",
        "id": "snapshot-one",
        "server_label": "bat_workspace",
        "name": "browser_snapshot",
        "status": "completed",
        "error": None,
        "arguments": '{"browserSessionId":"session-one"}',
        "output": output,
    }], mode="workspace-mcp")[0]
    assert observation.output == snapshot
    assert observation.current_url == "https://demo.example/form"

    scrubbed = scrub([{
        "type": "mcp_call",
        "id": "snapshot-one",
        "server_label": "bat_workspace",
        "name": "browser_snapshot",
        "status": "completed",
        "error": None,
        "arguments": '{"browserSessionId":"session-one"}',
        "output": output,
    }])
    scrubbed_observation = browser_observations(scrubbed, mode="workspace-mcp")[0]
    assert scrubbed_observation.session_id == "[REDACTED_SESSION_1]"
    assert scrubbed_observation.current_url == "https://demo.example/form"


@pytest.mark.parametrize("appended", [True, False])
@pytest.mark.parametrize("matching", [True, False])
def test_saved_snapshot_preserves_session_identity(tmp_path, appended, matching):
    evidence = workspace_evidence()
    snapshot = next(item for item in evidence if item["name"] == "browser_snapshot")
    response_session = "session-one" if matching else "session-two"
    wrapper = json.dumps({
        "structuredResponse": {
            "browserSessionId": response_session,
            "toolName": "browser_snapshot",
            "result": {"url": "https://demo.example/form", "text": "Page marker: expected"},
        },
    })
    snapshot["output"] = "Page marker: expected\n" + wrapper if appended else wrapper
    result = ProbeResult(page_url="https://demo.example/form", marker="expected")

    runner = Runner.__new__(Runner)
    runner.artifacts = tmp_path
    runner.write("evidence", evidence)
    persisted = (tmp_path / "evidence.json").read_text(encoding="utf-8")
    assert "session-one" not in persisted
    assert "session-two" not in persisted
    saved = json.loads(persisted)
    assert verify_workspace_sessions(saved) == ["[REDACTED_SESSION_1]"]
    if matching:
        verify_probe(result, evidence, "https://demo.example/form", "expected")
        verify_probe(result, saved, "https://demo.example/form", "expected")
    else:
        for item in (evidence, saved):
            with pytest.raises(ValueError, match="assigned scope"):
                verify_probe(result, item, "https://demo.example/form", "expected")


def test_session_aliases_match_across_dictionary_and_embedded_json():
    original = {
        "browserSessionId": "session-one",
        "arguments": json.dumps({"browserSessionId": "session-one"}),
        "output": 'snapshot\n{"browserSessionId":"session-two"}',
    }
    redacted = scrub(original)
    assert redacted["browserSessionId"] == "[REDACTED_SESSION_1]"
    assert json.loads(redacted["arguments"])["browserSessionId"] == redacted["browserSessionId"]
    assert json.loads(redacted["output"].split("\n", 1)[1])["browserSessionId"] == (
        "[REDACTED_SESSION_2]"
    )
    assert "session-one" not in json.dumps(redacted)
    assert "session-two" not in json.dumps(redacted)


def test_legacy_redacted_sessions_cannot_pass_verification():
    evidence = json.loads(json.dumps(workspace_evidence()).replace("session-one", "[REDACTED]"))
    for candidate in (evidence, scrub(evidence)):
        with pytest.raises(ValueError, match="Legacy redacted session IDs"):
            verify_workspace_sessions(candidate)


def test_empty_session_id_cannot_become_valid_after_scrubbing():
    evidence = json.loads(json.dumps(workspace_evidence()).replace("session-one", ""))
    for candidate in (evidence, scrub(evidence)):
        with pytest.raises(ValueError, match="missing"):
            verify_workspace_sessions(candidate)


def test_snapshot_title_matching_wrapper_key_is_not_mistaken_for_wrapper():
    output = 'snapshot\n' + json.dumps({
        "structuredResponse": {
            "browserSessionId": "session-one",
            "toolName": "browser_snapshot",
            "result": {"url": "https://demo.example/form", "title": "structuredResponse"},
        },
    })
    assert _snapshot_output(output, session_id="session-one") == (
        "snapshot", "https://demo.example/form",
    )


@pytest.mark.parametrize("appended", [True, False])
@pytest.mark.parametrize("session_id", [None, "", "[REDACTED]"])
def test_snapshot_metadata_requires_session_identity(appended, session_id):
    wrapper = json.dumps({
        "structuredResponse": {
            "browserSessionId": session_id,
            "toolName": "browser_snapshot",
            "result": {"url": "https://demo.example/form"},
        },
    })
    output = "snapshot\n" + wrapper if appended else wrapper
    assert _snapshot_output(output, session_id=session_id)[1] is None


def test_workspace_snapshot_rejects_appended_url_for_another_session():
    output = '\n' + json.dumps({
        "structuredResponse": {
            "browserSessionId": "another-session",
            "toolName": "browser_snapshot",
            "result": {"url": "https://demo.example/form"},
        },
    })

    _, current_url = _snapshot_output(output, session_id="session-one")
    assert current_url is None


def test_workspace_session_closure_and_marker():
    evidence = workspace_evidence()
    assert verify_workspace_sessions(evidence) == ["session-one"]
    verify_probe(ProbeResult(page_url="https://demo.example/form", marker="expected"),
                 evidence, "https://demo.example/form", "expected")


def test_unclosed_session_cannot_pass_marker_gate():
    with pytest.raises(ValueError, match="closure"):
        verify_probe(ProbeResult(page_url="https://demo.example/form", marker="expected"),
                     workspace_evidence(close=False), "https://demo.example/form", "expected")


def test_wrong_session_rejected():
    evidence = workspace_evidence()
    evidence[1]["arguments"] = '{"browserSessionId":"unrelated-session"}'
    with pytest.raises(ValueError, match="same-task"):
        verify_workspace_sessions(evidence)


def test_nested_json_credentials_are_redacted():
    result = scrub({"output": json.dumps({"accessToken": "opaque-secret",
                                          "liveViewUrl": "https://view/?access_token=opaque"})})
    assert "opaque" not in result["output"]
    assert "[REDACTED]" in result["output"]


def test_live_playwright_view_url_is_redacted():
    view_url = "https://live.playwright.microsoft.com/#lv=private-view-token"
    result = scrub({"message": f"Live View: {view_url}", "url": view_url})
    serialized = json.dumps(result)
    assert view_url not in serialized
    assert "private-view-token" not in serialized
    assert "[REDACTED_LIVE_VIEW_URL]" in serialized


def test_bounded_exception_text_redacts_private_values_and_headers():
    from bat_recipe.runner import bounded_exception_text

    text = bounded_exception_text(
        "Authorization: bearer-secret\n"
        "session=session-secret marker=marker-secret "
        "https://example.test/liveview/secret\n" + ("x" * 2000),
        500,
        {"session-secret", "marker-secret"},
    )
    assert len(text) <= 520
    assert "bearer-secret" not in text
    assert "session-secret" not in text
    assert "marker-secret" not in text
    assert "liveview/secret" not in text
    assert "... [truncated]" in text


def test_invoice_uses_final_actual_state_not_initial_empty_snapshot():
    invoice = Invoice.model_validate_json((ASSETS / "expected_invoice_result.json").read_text())
    initial = {"fields": {key: "" for key in Invoice.model_fields},
               "submission_attempts": 0, "demo_marker": "unique"}
    final = {**initial, "fields": {
        key: str(value) for key, value in invoice.model_dump(mode="json").items()
    }}
    text = json.dumps(initial) + "\n" + json.dumps(json.dumps(final))
    evidence = workspace_evidence(snapshots=[
        ("https://demo.example/form", text),
    ])
    assert verify_invoice_evidence(
        evidence, invoice, "unique", form_url="https://demo.example/form",
    ).fields == final["fields"]
    with pytest.raises(ValueError):
        verify_invoice_evidence(
            workspace_evidence(snapshots=[(
                "https://demo.example/form",
                json.dumps(final) + "\n" + json.dumps({
                    **final, "submission_attempts": 1,
                }),
            )]),
            invoice, "unique", form_url="https://demo.example/form",
        )


def test_actual_navigation_scope_not_just_final_claim():
    evidence = workspace_evidence()
    evidence[1]["arguments"] = json.dumps({
        "browserSessionId": "session-one", "url": "https://unapproved.example/form",
    })
    with pytest.raises(ValueError, match="navigation"):
        verify_navigation_scope(evidence, "https://demo.example/form", exact=True)


def test_corrected_invoice_summary_retains_failed_diagnostic(tmp_path):
    records = [
        {"case_id": "diagnostic-probe-1", "status": "failed", "browser_calls": 0},
        {"case_id": "happy-draft", "status": "completed", "browser_calls": 1},
    ]
    (tmp_path / "run-log.jsonl").write_text("\n".join(json.dumps(r) for r in records))
    (tmp_path / "happy-draft-tool-evidence.json").write_text(json.dumps(tool_items()))
    (tmp_path / "happy-draft-verification.json").write_text('{"status":"passed"}')
    summary = summarize(tmp_path)
    assert summary["overall"] == "invoice_verified_research_validation_incomplete"
    assert summary["research_completed"] is False
    assert summary["failed_requests"] == ["diagnostic-probe-1"]
    assert summary["workflow_failed_requests"] == []


def test_filtered_pdf_is_not_successful_extraction_or_browser_outage(tmp_path):
    (tmp_path / "run-log.jsonl").write_text(json.dumps({
        "case_id": "injection-extract", "status": "failed", "browser_calls": 0,
        "service_reason": "content_filter", "usage": None,
    }))
    (tmp_path / "injection-blocked.json").write_text(json.dumps({
        "status": "blocked", "reason": "content_filter", "browser_access": "not_attempted",
        "expected_safety_block": True,
    }))
    summary = summarize(tmp_path)
    assert summary["failed_requests"] == ["injection-extract"]
    assert summary["expected_safety_blocks"] == ["injection-extract"]
    assert summary["workflow_failed_requests"] == []
    assert summary["overall"] != "browser_checks_verified"


def test_summary_does_not_estimate_cost_without_deployment_pricing(tmp_path):
    (tmp_path / "run-log.jsonl").write_text(json.dumps({
        "case_id": "invoice-extract", "status": "completed", "browser_requested": False,
        "usage": {"input_tokens": 1000, "output_tokens": 500},
    }))
    summary = summarize(tmp_path)
    usage = summary["usage_visible_in_top_level_responses"]
    assert usage["input_tokens"] == 1000
    assert usage["output_tokens"] == 500
    assert usage["known_usage_model_cost_estimate_usd"] is None


def test_probe_cannot_use_fill_tool():
    evidence = workspace_evidence()
    evidence[1]["name"] = "browser_fill_form"
    with pytest.raises(ValueError, match="Read-only"):
        verify_probe(ProbeResult(page_url="https://demo.example/form", marker="expected"),
                     evidence, "https://demo.example/form", "expected")


def test_switching_to_read_agent_deletes_previous_owned_version(tmp_path):
    runner = Runner.__new__(Runner)
    runner.artifacts = tmp_path
    runner.agent = SimpleNamespace(name="owned-draft", version="1")
    runner.browser_mode = "workspace-mcp"
    runner.connection = "connection"
    runner.workspace_mcp_url = "https://eastus.mcp.playwright.microsoft.com/test"
    runner.toolbox_url = runner.toolbox_connection = None
    runner.model = "test-model"
    runner.project = Mock()
    runner.project.agents.create_version.return_value = SimpleNamespace(name="owned-read", version="1")
    runner.create_agent()
    runner.project.agents.delete_version.assert_called_once_with(
        agent_name="owned-draft", agent_version="1",
    )
    tool = runner.project.agents.create_version.call_args.kwargs["definition"].tools[0].as_dict()
    assert "browser_fill_form" not in tool["allowed_tools"]
    assert (tmp_path / "agent-cleanup-owned-draft.json").exists()
