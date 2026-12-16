Turn an Azure Functions inventory into a cited upgrade backlog without looking up support dates for each app by hand. This recipe is for developers and platform teams who need to decide which apps to review first.

A Microsoft Foundry Prompt Agent uses two tools in one Responses API request: Microsoft Learn MCP looks up support guidance, and Code Interpreter reads the inventory and writes `upgrade_plan.csv`. Use this pattern when a decision depends on changing public guidance and you need a file someone can review. Keep the tool loop in Foundry, but check the file in your application before acting on it. The agent doesn't connect to or modify any Function apps.

**By the end of this recipe, you'll be able to:**
- Configure a Prompt Agent to combine Microsoft Learn MCP research and Code Interpreter file generation in a Responses API request.
- Retrieve a generated CSV from the response's file citation and save it locally.
- Validate the CSV schema, inventory coverage, deadlines, source URLs, and known sample cases before using the backlog.

## Prerequisites

- Python 3.11 or later and a Jupyter notebook kernel. Open this notebook from your Forgebook clone; the sample CSV is included.
- A [Microsoft Foundry project and model deployment](https://learn.microsoft.com/en-us/azure/foundry/tutorials/quickstart-create-foundry-resources). The example uses `gpt-5-mini`. Use a deployment that supports both MCP and Code Interpreter.
- [Azure CLI](https://learn.microsoft.com/en-us/cli/azure/install-azure-cli) and a Microsoft Entra ID identity with the [Azure AI User role](https://learn.microsoft.com/en-us/azure/foundry/concepts/rbac-foundry) on the project. Set `FOUNDRY_PROJECT_ENDPOINT` and, if your deployment is named differently, `FOUNDRY_MODEL`.
- Allow a few minutes once your project is ready. The request uses billed model tokens and a [Code Interpreter session](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/code-interpreter). This recipe creates an agent version, a conversation, and an uploaded file in your project. The cleanup cell removes them.

## 1. Connect to the Foundry project

Install the SDKs in the notebook kernel.

```python
%pip install azure-ai-projects==2.12.0 azure-identity==1.27.1
```

Run `az login` in your terminal. In the [Foundry portal](https://ai.azure.com), copy the **Project endpoint** from your project's overview and the deployment name from **Models + endpoints**. Or use the Azure CLI, replacing the placeholders with your resource group, Foundry account, and project names:

```bash
az cognitiveservices account project show -g <resource-group> -n <account> --project-name <project> --query properties.endpoints -o json
az cognitiveservices account deployment list -g <resource-group> -n <account> --query '[].name' -o tsv
```

Set `FOUNDRY_PROJECT_ENDPOINT` to the URL ending in `/api/projects/<project>`, not the resource-level OpenAI endpoint. Set `FOUNDRY_MODEL` to the deployment name if it isn't `gpt-5-mini`. Set these in the environment that launches Jupyter, or with `%env` in your own session. The [project client](https://learn.microsoft.com/en-us/python/api/azure-ai-projects/azure.ai.projects.aiprojectclient) uses `DefaultAzureCredential` to pick up your CLI sign-in.

```python
import csv
import os
from datetime import date
from io import StringIO
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from uuid import uuid4

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import (
    AutoCodeInterpreterToolParam,
    CodeInterpreterTool,
    MCPTool,
    PromptAgentDefinition,
)
from azure.identity import DefaultAzureCredential

project_endpoint = os.getenv("FOUNDRY_PROJECT_ENDPOINT")
if not project_endpoint:
    raise RuntimeError("Set FOUNDRY_PROJECT_ENDPOINT in the notebook environment.")

model_deployment = os.getenv("FOUNDRY_MODEL", "gpt-5-mini")
credential = DefaultAzureCredential()
project = AIProjectClient(endpoint=project_endpoint, credential=credential)
client = project.get_openai_client()
inventory_file = agent = conversation = None
```

## 2. Inspect and upload the inventory

The ten sample rows describe app owners, operating systems, hosting plans, Functions host versions, and worker runtimes. The host and worker columns answer different questions: an app on host 4.x can still need a worker upgrade. Read the sample before uploading it so you can compare the inputs with the backlog later.

```python
inventory_path = Path("data/functions-upgrade-analyst/functions_inventory.csv")
if not inventory_path.is_file():
    inventory_path = Path("notebooks") / inventory_path
if not inventory_path.is_file():
    raise FileNotFoundError("Open the notebook from the Forgebook clone or its notebooks folder.")

with inventory_path.open(encoding="utf-8-sig", newline="") as csv_file:
    inventory_rows = list(csv.DictReader(csv_file))

inventory = {}
for row in inventory_rows:
    app_name = row["app_name"].strip()
    if not app_name or app_name in inventory:
        raise ValueError(f"Inventory app_name is blank or duplicated: {app_name!r}")
    row["app_name"] = app_name
    inventory[app_name] = row

print(f"{len(inventory)} apps in the sample inventory")
for row in list(inventory.values())[:4]:
    print(f"{row['app_name']}: host {row['functions_host']}, "
          f"{row['worker_runtime']} {row['runtime_version']} on {row['hosting_plan']}")
```

Upload the CSV with the [project files client](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/code-interpreter). The file ID is what gives Code Interpreter access to the inventory; you don't need to paste the rows into the prompt. If you adapt this recipe, upload only data authorized for use in your Foundry project and keep private inventory details out of public MCP queries.

```python
with inventory_path.open("rb") as csv_file:
    inventory_file = client.files.create(purpose="assistants", file=csv_file)

print(f"Uploaded {inventory_path.name} to the project.")
```

## 3. Define the agent's decision and tools

**When to use:** Put the decision rule in a Prompt Agent when you want the same rule and tool permissions to apply to every request, but callers need to change inputs such as the cutoff.

**What it does:** [Microsoft Learn MCP](https://learn.microsoft.com/en-us/training/support/mcp) searches and fetches public docs. [Code Interpreter](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/code-interpreter) reads the inventory and generates the CSV. The MCP allowlist is limited to two read-only tools, so this example doesn't pause for approval. Don't reuse that approval setting for tools that write data or change resources.

**How to adapt:** Keep the output columns explicit. Change the research criteria and cutoff for another inventory, but keep the source URL and leave a date blank when the docs don't give one. The [Prompt Agent API](https://learn.microsoft.com/en-us/azure/foundry/agents/quickstarts/prompt-agent) saves the instructions and tool configuration as a version.

```python
backlog_columns = ["app_name", "owner_team", "assessment_status", "deadline", "issue", "recommended_action", "source_url", "assessment_notes"]
instructions = f"""You assess upgrade readiness for Azure Functions apps.
Use Code Interpreter to read the attached inventory. Assess every app exactly
once; never omit an app. For every app, check the
Functions host, worker runtime, and hosting plan using Microsoft Learn search
and fetch. Search by product and version, not by app name or owner.

Include apps with a documented end-of-support deadline on or before the cutoff,
or apps that Microsoft Learn explicitly lists as unsupported without giving a date.
For flagged apps, use the earliest applicable deadline and a supported
upgrade path for its OS and plan.
Use YYYY-MM-DD for an exact deadline, YYYY-MM if the source only gives a month,
or a blank deadline if the app is already unsupported but no date is documented.
Do not infer an exact day. Sort known deadlines earliest first, with month-only
dates first within their month and blank deadlines last.

The CSV is a complete assessment register. Use these exact columns:
{','.join(backlog_columns)}
Write exactly one row per inventory app, preserving app_name and owner_team.
Set assessment_status to exactly one of: flagged, reviewed_no_action, or
unable_to_assess. For flagged rows, fill deadline (blank only when the app is
already unsupported and no date is documented), issue, recommended_action,
source_url, and assessment_notes. source_url must be a Microsoft Learn page
supporting the finding. For reviewed_no_action rows, leave deadline, issue, and
recommended_action blank; provide a Microsoft Learn source_url and explain in
assessment_notes why no qualifying issue was found by the cutoff. For
unable_to_assess rows, leave deadline, issue, recommended_action, and source_url
blank and explain what information or guidance was missing in assessment_notes.
Do not invent a status or infer a result when evidence is insufficient. Sort
flagged rows first by documented deadline (earliest first, month-only before
exact dates within a month, blank dates last), then list reviewed_no_action and
unable_to_assess rows in inventory order. Write a UTF-8 CSV named
upgrade_plan.csv and return a link to it. In your answer, report counts for all
three statuses and name apps that could not be assessed.
"""

agent = project.agents.create_version(
    agent_name=f"functions-upgrade-analyst-{uuid4().hex[:8]}",
    definition=PromptAgentDefinition(
        model=model_deployment,
        instructions=instructions,
        tools=[
            MCPTool(
                server_label="microsoft_learn",
                server_url="https://learn.microsoft.com/api/mcp",
                allowed_tools=["microsoft_docs_search", "microsoft_docs_fetch"],
                require_approval="never",
            ),
            CodeInterpreterTool(container=AutoCodeInterpreterToolParam(file_ids=[inventory_file.id])),
        ],
    ),
)
print(f"Created {agent.name}, version {agent.version}.")
```

## 4. Ask for the backlog in one request

Create a conversation and send one [Responses API](https://learn.microsoft.com/en-us/azure/foundry/agents/quickstarts/prompt-agent) request to the exact agent version. You're not sequencing tool calls in Python: Foundry runs the tool loop. The request can take a few minutes while the agent looks up guidance and writes the file. If your project has tracing configured, open the trace to see the calls the agent actually made.

```python
cutoff = date(2027, 12, 31)
conversation = client.conversations.create()
response = client.responses.create(
    conversation=conversation.id,
    input=f"Which Function apps need attention on or before {cutoff.isoformat()}? "
          "Give the upgrade path and attach upgrade_plan.csv for our backlog.",
    extra_body={"agent_reference": {
        "type": "agent_reference", "name": agent.name, "version": agent.version,
    }},
)

if response.status != "completed":
    details = response.error or response.incomplete_details
    raise RuntimeError(f"Analysis did not complete ({response.status}): {details}")

print(response.output_text)
```

## 5. Download the file, not the chat link

A `sandbox:` link in the text isn't a local file. Use the `container_file_citation` annotation to find the file and container IDs, then use the project client to [retrieve the bytes](https://learn.microsoft.com/en-us/azure/foundry/agents/how-to/tools/code-interpreter). Treat a missing or ambiguous citation as a failure rather than saving a text answer as CSV.

```python
backlog_name = "upgrade_plan.csv"
file_matches = {
    (annotation.container_id, annotation.file_id)
    for item in response.output if item.type == "message"
    for part in item.content if part.type == "output_text"
    for annotation in part.annotations
    if annotation.type == "container_file_citation"
    and PurePosixPath(annotation.filename).name == backlog_name
}
if len(file_matches) != 1:
    raise RuntimeError(f"Expected one {backlog_name} attachment; found {len(file_matches)}.")

container_id, file_id = next(iter(file_matches))
csv_bytes = client.containers.files.content.retrieve(file_id, container_id=container_id).read()
```

## 6. Check the result before saving it

The CSV is a complete assessment register, not just a list of flagged apps. Check that every inventory app appears exactly once with one of three statuses: `flagged`, `reviewed_no_action`, or `unable_to_assess`. Flagged rows are backlog items; the other statuses make omissions visible. The code checks app names, owner teams, required evidence for each status, cutoff, and flagged-row sort order. The link check verifies the source domain, not that the page supports the claim.

For this sample, [the Functions runtime support table](https://learn.microsoft.com/en-us/azure/azure-functions/functions-versions) gives two useful spot checks:

| Inventory row | Expected deadline | Upgrade direction |
| --- | --- | --- |
| `legacy-sync`: Functions host 1.x | 2026-09-14 | Migrate to host 4.x |
| `orders-api`: .NET 8 in-process on host 4.x | 2026-11-10 | Move to the isolated worker model |

The remaining apps should each have an explicit assessment status. Results can change as the docs change; review the cited evidence and proposed upgrade paths before assigning work, especially where a language upgrade also requires a hosting plan change.

```python
reader = csv.DictReader(StringIO(csv_bytes.decode("utf-8-sig"), newline=""))
if reader.fieldnames != backlog_columns:
    raise ValueError(f"Unexpected CSV columns: {reader.fieldnames}")

assessed_apps = {}
reported_deadlines = {}
sort_keys = []
for row in reader:
    if None in row or any(value is None for value in row.values()):
        raise ValueError(f"Malformed CSV row at line {reader.line_num}.")
    app_name = row["app_name"]
    status = row["assessment_status"]
    deadline = row["deadline"]
    if app_name not in inventory or app_name in assessed_apps:
        raise ValueError(f"Unknown or duplicate app in the assessment: {app_name}")
    if row["owner_team"] != inventory[app_name]["owner_team"]:
        raise ValueError(f"Owner differs from the inventory for {app_name}.")
    if status not in {"flagged", "reviewed_no_action", "unable_to_assess"}:
        raise ValueError(f"Invalid assessment status for {app_name}: {status}")

    source_url = row["source_url"].strip()
    if source_url:
        source = urlsplit(source_url)
        if source.scheme != "https" or source.netloc != "learn.microsoft.com":
            raise ValueError(f"Expected a Microsoft Learn source URL for {app_name}.")

    if status == "flagged":
        if not row["issue"].strip() or not row["recommended_action"].strip() or not source_url:
            raise ValueError(f"Flagged app is missing its issue, action, or source: {app_name}")
    elif status == "reviewed_no_action":
        if deadline or row["issue"].strip() or row["recommended_action"].strip() or not source_url:
            raise ValueError(f"No-action assessment has inconsistent finding fields: {app_name}")
        if not row["assessment_notes"].strip():
            raise ValueError(f"No-action assessment needs an explanation: {app_name}")
    else:
        if deadline or row["issue"].strip() or row["recommended_action"].strip() or source_url:
            raise ValueError(f"Unable-to-assess row must not claim a finding: {app_name}")
        if not row["assessment_notes"].strip():
            raise ValueError(f"Unable-to-assess row needs an explanation: {app_name}")

    if status == "flagged" and deadline:
        normalized = f"{deadline}-01" if len(deadline) == 7 else deadline
        parsed = date.fromisoformat(normalized)
        if parsed.isoformat() != normalized or parsed > cutoff:
            raise ValueError(f"Invalid or out-of-scope deadline for {app_name}: {deadline}")
    if status == "flagged":
        sort_keys.append((not deadline, deadline))
        reported_deadlines[app_name] = deadline
    assessed_apps[app_name] = status

missing_apps = set(inventory) - set(assessed_apps)
if missing_apps:
    raise ValueError(f"Inventory apps missing from assessment: {sorted(missing_apps)}")
if set(assessed_apps) != set(inventory):
    raise ValueError("Assessment app names do not match the inventory.")

if sort_keys != sorted(sort_keys):
    raise ValueError("Sort flagged deadlines earliest first and blank deadlines last.")

expected_deadlines = {"legacy-sync": "2026-09-14", "orders-api": "2026-11-10"}
for app_name, expected in expected_deadlines.items():
    if assessed_apps.get(app_name) != "flagged":
        raise ValueError(f"Sample spot check: {app_name} must be flagged.")
    actual = reported_deadlines.get(app_name)
    if actual != expected:
        raise ValueError(f"Sample spot check: {app_name} expected {expected}, got {actual}.")

output_path = Path("artifacts") / backlog_name
output_path.parent.mkdir(exist_ok=True)
output_path.write_bytes(csv_bytes)
status_counts = {status: list(assessed_apps.values()).count(status) for status in ("flagged", "reviewed_no_action", "unable_to_assess")}
unable_to_assess = [name for name, status in assessed_apps.items() if status == "unable_to_assess"]
print(f"Saved assessments for {len(assessed_apps)} inventory apps to {output_path}.")
print(f"Status counts: {status_counts}; unable to assess: {unable_to_assess or 'none'}.")
print("Both sample deadlines matched.")
```

## Cleanup

Run this cell after downloading the file, or after a failure before restarting the notebook. It removes the conversation, recipe agent version, and uploaded inventory from your project. It leaves the local CSV in `artifacts/`. A successful rerun replaces that CSV.

```python
if conversation is not None:
    client.conversations.delete(conversation.id)
    conversation = None
if agent is not None:
    project.agents.delete_version(agent_name=agent.name, agent_version=agent.version)
    agent = None
if inventory_file is not None:
    client.files.delete(inventory_file.id)
    inventory_file = None

client.close()
project.close()
credential.close()
```

## Troubleshooting and adapting the recipe

| Symptom | What to check |
| --- | --- |
| Authentication or permission error | Check your CLI sign-in, the project endpoint, and your role on that project. |
| Model or tool rejected | Check the deployment name and whether that model supports both tools. If the project restricts outbound access, confirm it can reach `learn.microsoft.com`. |
| Text response with no CSV | Check the response and, if available, the trace for a successful Code Interpreter call. After cleanup, retry with fewer rows, keeping the two spot-check apps. |
| CSV fails a spot check | Compare the cited page with the input row. Fix missing inventory fields or tighten the instructions before relying on the results. |

To try a different planning horizon, change `cutoff` and update the spot checks to match. For your own inventory, replace the sample and its two known cases with a small set of apps you have already assessed. Keep the same boundary: let Foundry use tools to produce the file, then check the evidence and output contract before importing it into a backlog.

## What you accomplished

- Configured one Prompt Agent request to use Microsoft Learn MCP for support guidance and Code Interpreter to create `upgrade_plan.csv`.
- Retrieved the generated CSV from the response's file citation and saved it under `artifacts/`.
- Checked that every inventory app appears exactly once as `flagged`, `reviewed_no_action`, or `unable_to_assess`, then validated owner teams, required evidence, flagged deadlines and order, Microsoft Learn URL domains, and two known sample deadlines. The checks verify the source domain, not that each page supports the agent's claim; review the cited evidence and upgrade path before assigning work.