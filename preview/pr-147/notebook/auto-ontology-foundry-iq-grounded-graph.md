A VP of Supply Chain at Wide World Importers (WWI) asks: *"Are our recent customer delivery escalations isolated incidents, or connected to a broader supplier issue? Which customers are affected, and what does the data tell us?"*

If your structured data is already modeled in NVIDIA Auto Ontology, this recipe shows how to reuse that model so a Foundry IQ agent can answer it across documents and SQL. The agent can read the escalation emails and contracts, and it can query purchase orders and stock movements. The hard part is connecting the two. Documents say "Wingtip HQ" and "the sushi USB"; the database says customer 401 and stock item 4. This recipe teaches an agent how your business works by reusing a structured business model, NVIDIA Auto Ontology's model of the WWI database, to understand documents in Foundry IQ, and then joins documents to SQL by row ID instead of by name.

The recipe follows the VP's question through four chapters:

1. **Discover:** find which theme in the document estate the question is about.
2. **Connect:** build a Foundry IQ entity graph under an ontology derived from Auto Ontology, and ground every database entity it extracts to its SQL row ID.
3. **Quantify:** pass those row IDs from the knowledge base to ID-only SQL tools.
4. **Decide:** compose a cited answer, and state what the evidence can't show.

**Grounding is the part that makes it work.** On names-only documents, plain hybrid retrieval, an ungrounded graph and a grounded graph all answered the document questions (9 of 9). Only grounded graphs returned row IDs, and only the grounded graph built under the Auto Ontology ontology let the agent finish the trip to SQL: 3 of 3 runs, against 0 of 3 for every other configuration, including the default ontology with the same grounding.

### What you'll learn

- Convert an NVIDIA Auto Ontology export into a Foundry IQ extraction ontology, and separate what the ontology does (semantic alignment) from what grounding does (identity resolution).
- Build a Foundry IQ entity graph whose database entities carry SQL row IDs.
- Configure a knowledge base that answers multi-hop graph questions over MCP.
- Pass row IDs from Foundry IQ to ID-only SQL tools, and measure what each part adds.

**Who this is for:** teams whose structured data is modeled in NVIDIA Auto Ontology (or another semantic layer that exports keys and joins) and who want agents to answer across documents and SQL.

| | |
|---|---|
| **Last verified** | December 19, 2026: every code cell ran live against Azure AI Search Basic, with `foundry-iq-skills` 0.3.9 and API `2026-11-01-preview` |
| **Difficulty** | Advanced |
| **Time** | About 60 minutes for the Azure steps, including two graph builds of 5–12 minutes each. Generating the Auto Ontology export is extra and depends on your Docker and model setup. |
| **Cost** | Three parts. Model tokens: each graph build plan estimated USD 0.06–0.33, and the plan shows its own estimate before you approve it; the knowledge base and agent calls bill to the same deployments ([Azure OpenAI pricing](https://azure.microsoft.com/pricing/details/cognitive-services/openai-service/)). Azure AI Search Basic bills hourly until you delete it ([Azure AI Search pricing](https://azure.microsoft.com/pricing/details/search/)). The two storage accounts hold 20 small documents and the graph cache, so their charge is small but separate. Auto Ontology's own model calls, made while generating the export, bill to the model provider you configure for it and aren't included here. |

### How it works

**Build time.** Auto Ontology's export supplies the classes and joins. A converter turns it into a Foundry IQ extraction ontology plus a grounding list, and Foundry IQ extracts an entity graph from the documents under that ontology.

![Build time: NVIDIA Auto Ontology exports datasets, keys and joins; ossie_to_owl.py combines the export with alignment.json into an extraction ontology and a grounding list; Foundry IQ extracts an entity graph from contracts, escalations and supplier notices, using the grounding index, and publishes a knowledge base whose nodes carry urn:wwi row IDs.](media/auto-ontology-foundry-iq-grounded-graph/01-build-time.png)

**Query time.** The agent calls the knowledge base over MCP, gets cited passages plus graph rows with row IDs, and passes the IDs to SQL tools that accept nothing else.

![Query time: the agent calls knowledge_base_retrieve on the knowledge base MCP endpoint; agentic retrieval runs a graph query from escalation to item to supplier and a document search; the agent receives urn:wwi:purchasing.suppliers:12 and stock items 4 and 5 with cited passages, calls the SQL metrics tool with the supplier ID, and answers with citations and SQL numbers.](media/auto-ontology-foundry-iq-grounded-graph/02-query-time.png)

### Two kinds of alignment

| | Semantic alignment | Identity resolution |
|---|---|---|
| Question it answers | What kinds of things and relationships matter? | Which database row is this mention? |
| Example | An escalation *concerns* a stock item; a stock item *is supplied by* a supplier | "Wingtip HQ" is `urn:wwi:sales.customers:401`; "Tailspin Sylvanite" is a different customer, 2 |
| Comes from | The Auto Ontology export (classes, keys, joins), converted by `ossie_to_owl.py` | `alignment.json`: rows, aliases and codes you list, turned into a grounding list |
| Without it | The graph extracts generic or inconsistent types | Every mention stays a free-text name, so SQL can't use it |

**What's manual.** Auto Ontology provides the structure: datasets, primary keys and joins. It doesn't know that your contracts call customer 401 "Wingtip HQ". `alignment.json` holds that instance-level knowledge: 10 database rows with 14 aliases, 2 document-only classes (Escalation, Policy), 4 document entities and 4 document relationships. It's integration work you write and review, like a mapping table. An Auto Ontology schema doesn't convert automatically into a complete business ontology.

### What this recipe uses from Auto Ontology

| Auto Ontology capability | Used here |
|---|---|
| Schema discovery: datasets, fields and primary keys | Yes. Classes and key columns come from the export. |
| Relationship discovery: joins between datasets | Yes. Joins between the kept classes become graph relationships. |
| Semantic enrichment: business descriptions | Yes. Dataset descriptions become class comments that guide extraction. |
| Metrics and certified SQL attributes | No. The SQL tools here are the recipe's own queries. |
| Reconciliation of definitions across systems | No |
| Apache Ossie import and export | Yes. The converter reads the Ossie export. |
| Agent access over MCP | No. See *Option A and Option B* in Chapter 4. |
| Text-to-SQL | No. The agent uses fixed, ID-only SQL tools. |

See the [NVIDIA Auto Ontology repository](https://github.com/NVIDIA/auto-ontology) for each capability.

## Prerequisites

- An Azure subscription where you can [create an Azure AI Search service](https://learn.microsoft.com/azure/search/search-create-service-portal) (Basic or higher was tested) and two storage accounts, or existing ones you can connect. Step 3 can also let the plugin create them.
- A [Foundry resource](https://learn.microsoft.com/azure/foundry/tutorials/quickstart-create-foundry-resources) with a chat deployment (`gpt-5.4` was tested) and a `text-embedding-3-large` deployment. See [Deploy Foundry Models](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/deploy-foundry-models). This recipe ran with every resource in one region, `westus3`; a cross-region setup wasn't tested. Before you pick a region, check [Supported regions for Foundry IQ (Azure AI Search)](https://learn.microsoft.com/azure/search/search-region-support) and [Region availability for Foundry Models sold by Azure](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure-region-availability).
- Your signed-in user needs **Search Service Contributor** and **Search Index Data Contributor** on the Search service. The agent identity needs **Search Index Data Reader** at the Search **service** scope (a knowledge-base-scoped role doesn't authorize MCP) and **Cognitive Services OpenAI User** on the model resource. To grant the Search roles, see [Assign built-in roles](https://learn.microsoft.com/azure/search/search-security-rbac#assign-built-in-roles). The Search service's own system-assigned identity also needs roles on the model resource and both storage accounts; you don't assign those by hand. In Step 2, `entity-graph-provision connect` checks them and returns one `needs_setup` plan that lists each missing role and scope, and `connect-apply` grants them after you approve it, so your user needs permission to create role assignments (for example, Owner or User Access Administrator) on those resources. For the model role, see [Role-based access control for Microsoft Foundry](https://learn.microsoft.com/azure/foundry/concepts/rbac-foundry), or run `az role assignment create --assignee <principal-id> --role "Cognitive Services OpenAI User" --scope <model-resource-id>` ([Assign Azure roles using Azure CLI](https://learn.microsoft.com/azure/role-based-access-control/role-assignments-cli)).

> **Why there's no API-key quick start.** Every call in this recipe uses Microsoft Entra ID. The Foundry IQ plugin's connect step blocks a Search service that only accepts keys, and the graph build has Search call your models and storage through its managed identity, so the role assignments above are needed whichever way you authenticate. The knowledge base MCP endpoint also takes an Entra bearer token from the agent. A key path would add a second setup without removing any.
- [GitHub Copilot CLI](https://docs.github.com/copilot/how-tos/set-up/install-copilot-cli) with the `foundry-iq-skills` plugin (v0.3.9 tested): `copilot plugin marketplace add microsoft/azure-skills`, then `copilot plugin install foundry-iq-skills@azure-skills`.
- Python 3.10 or later and the Azure CLI, signed in with `az login`.
- A Bash shell for the plugin commands in Steps 2 and 6. On Windows, run them in [WSL](https://learn.microsoft.com/windows/wsl/install) or GitHub Codespaces. *Configure your environment* and *Clean up* also show PowerShell.

> **Platform note.** If the plugin's `setup` step reports that no runtime is available for your machine, for example on Windows on Arm, run the recipe in GitHub Codespaces or another Linux x64 environment.

> **Search service choice.** The plugin's default path creates a Search service for you. To use a service you already have (this recipe was verified on Basic), bind it with `entity-graph-provision connect`. Both paths produce the same build arguments.

From the repository root, install the tested Python packages:

```bash
python -m pip install -r notebooks/data/auto-ontology-foundry-iq-grounded-graph/requirements.txt
```

### Generate the Auto Ontology export

Auto Ontology builds its model from the WWI sample that ships with NVIDIA's [`auto-ontology-eval`](https://github.com/NVIDIA/auto-ontology-eval) repository. You need [uv](https://docs.astral.sh/uv/), Docker and a model API key for Auto Ontology (see that repository's *Models* section).

1. Start Auto Ontology and its Postgres: in an [`auto-ontology`](https://github.com/NVIDIA/auto-ontology) checkout, run `cp .env.example .env && docker compose up -d --build`, then sign in at `http://localhost:3000`.
2. Ingest and compile WWI without running the benchmark:

   ```bash
   git clone https://github.com/NVIDIA/auto-ontology-eval.git && cd auto-ontology-eval
   uv sync && cp .env.example .env   # set DEFAULT_MODELS_API_KEY and point CONNECTION_STRINGS at .../wideworldimporters
   uv run python scripts/seed/seed_wwi.py --database-name wideworldimporters --drop
   uv run python main.py --database-name wideworldimporters --skip-eval
   ```

3. In Auto Ontology, open **Settings > Import / Export**, export the `wideworldimporters` model as **Apache Ossie** YAML, and save it in your Forgebook clone (not the `auto-ontology-eval` checkout) as `<forgebook-clone>/notebooks/data/auto-ontology-foundry-iq-grounded-graph/ossie-export.yaml`. The file is git-ignored.

Step 1 validates it: the converter stops if a table, key or join that `alignment.json` needs is missing.

### The example data

- `ossie-export.yaml`: your NVIDIA Auto Ontology export of the public Wide World Importers (WWI) database. The recipe doesn't ship one; generate it as shown next.
- `alignment.json`: the ten WWI rows the documents talk about, with their aliases, plus four coded document-only entities such as `ESC-TS-01`.
- `corpus-names/`: 20 short synthetic documents (contracts, escalations, product cards, a supplier notice) that mention entities **by name only**, the way real documents do.
- The SQL tables come from NVIDIA's public [`auto-ontology-eval`](https://github.com/NVIDIA/auto-ontology-eval) repository at a pinned revision. Step 5 downloads them.
- `corpus-inbox/`: 72 synthetic background notes across six themes, used only for the topic graph in Chapter 1.
- `measured-results.json`: the results this recipe quotes, with service names and endpoints removed.

## Configure your environment

You need four values. Find each one in the portal or with the Azure CLI:

| Variable | Portal | Azure CLI |
|---|---|---|
| `AZURE_SEARCH_ENDPOINT` | Azure portal > your search service > **Overview** > **Url** | `az search service list -g <resource-group> --query "[].name" -o tsv`, then use `https://<name>.search.windows.net` |
| `AZURE_OPENAI_ENDPOINT` | Azure portal > your Foundry or Azure OpenAI resource > **Resource Management** > **Keys and Endpoint** | `az cognitiveservices account show -n <resource> -g <resource-group> --query properties.endpoint -o tsv` |
| `AZURE_OPENAI_DEPLOYMENT` | Foundry portal > your project's model deployments | `az cognitiveservices account deployment list -n <resource> -g <resource-group> --query "[].name" -o tsv` |
| `FIQ_PLUGIN_KB` | Optional. Step 2's `publish` prints the knowledge base name; you can paste it in Step 3 instead | See Step 2 |

Set them in the shell that launches Jupyter. All calls use Microsoft Entra ID, so there are no keys to copy.

```bash
export AZURE_SEARCH_ENDPOINT='https://<search>.search.windows.net'
export AZURE_OPENAI_ENDPOINT='https://<resource>.openai.azure.com'
export AZURE_OPENAI_DEPLOYMENT='<chat-deployment>'
export FIQ_AGENT_KB='wwi-agent-kb'
```

In PowerShell, use `$env:AZURE_SEARCH_ENDPOINT = 'https://<search>.search.windows.net'`, and so on for each variable.

```python
import json
import os
import subprocess
import sys
from pathlib import Path

for name in ("AZURE_SEARCH_ENDPOINT", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_DEPLOYMENT"):
    if not os.environ.get(name, "").strip():
        raise RuntimeError(f"Set {name} in the shell that launches Jupyter, then restart the kernel.")

SEARCH = os.environ["AZURE_SEARCH_ENDPOINT"].rstrip("/")
AOAI = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
DEPLOYMENT = os.environ["AZURE_OPENAI_DEPLOYMENT"]
PLUGIN_KB = os.environ.get("FIQ_PLUGIN_KB", "")
AGENT_KB = os.environ.get("FIQ_AGENT_KB", "wwi-agent-kb")

SLUG = "auto-ontology-foundry-iq-grounded-graph"
candidates = [Path("data") / SLUG, Path("notebooks") / "data" / SLUG]
DATA_DIR = next((p.resolve() for p in candidates if (p / "ossie_to_owl.py").is_file()), None)
if DATA_DIR is None:
    raise RuntimeError("Start Jupyter from the repository root or the notebooks folder.")
sys.path.insert(0, str(DATA_DIR / "tools"))
print("Data folder:", Path(os.path.relpath(DATA_DIR)).as_posix())
```

## Chapter 1: Discover

The VP's question is open-ended. Before you trace a supplier issue, you need to know which part of the document estate it's about. A Foundry IQ topic graph groups passages into labeled themes, so an agent can see the landscape and then drill into one theme. See [Knowledge graph features overview](https://learn.microsoft.com/azure/search/knowledge-graph-features-overview) and [Diversify vector query results with a topic graph](https://learn.microsoft.com/azure/search/vector-search-how-to-topic-graph).

To make discovery meaningful, the recipe adds an operations inbox: `corpus-inbox/` holds 72 synthetic notes across six background themes, alongside the 20 escalation-slice documents. The plugin's topic graph build over all 92 passages took about 2 minutes and 7 naming calls. To reproduce it, see *Optional: reproduce the topic graph from Chapter 1* after Step 2.

| Topic the graph found | Share of passages |
|---|---|
| **Tailspin HQ rebate and delivery** (the escalation slice) | 20% |
| Co-marketing campaigns | 14% |
| Supplier onboarding verification holds | 14% |
| Pricing updates | 13% |
| Damaged shipments and returns | 13% |
| Delivery issues | 13% |
| Duplicate billing and credit notes | 13% |

Without being told, the topic graph recovered all six background themes and put the 20 escalation documents into their own topic. That topic is where the VP's question leads.

**Does topic sampling change what retrieval returns?** The same 6 broad questions ran as top-10 vector queries on the content index, once without topic sampling and once with each topic mode:

| Top 10 results, 6 discovery questions | No topic sampling | `balanced` | `diverse` (factor 0.5) |
|---|---|---|---|
| Themes covered, out of 7 (average) | 2.7 | 6.2 | 6.7 |
| Questions where the escalation slice appears | 4 of 6 | 6 of 6 | 6 of 6 |

Topic sampling spreads a small result budget across the themes, so the escalation slice isn't crowded out. Two limits to note:
- **The knowledge base path showed no difference.** Through a knowledge base at minimal reasoning effort, `none` and `diverse` returned the same top 10, so the effect above is measured at the Search vector-query level.
- **This is a measurement, not an evaluation.** Six questions on 92 synthetic passages measure coverage, not answer quality.

Two questions from the escalation slice carry the rest of the recipe:

- **Connect:** *Which suppliers supply the stock items involved in delivery escalations from Tailspin HQ and Wingtip HQ?*
- **Quantify:** *How reliable is that supplier, and how much of those items moved?*

## Chapter 2: Connect

Connecting documents to the business model takes four steps: convert the Auto Ontology export, build the grounded graph, give agents a knowledge base that can do multi-hop, and call it over MCP.

### Step 1. Convert the Auto Ontology export

- **When:** your structured model already lives in Auto Ontology (or another layer that exports tables, keys and joins), and documents mention the same business entities.
- **What:** `ossie_to_owl.py` writes an extraction ontology from the export and a grounding list from `alignment.json`. The ontology tells Foundry IQ which entity types and relationships to extract; the grounding list tells it which row each name means.
- **How to adapt:** point it at your export and list the rows your documents mention in `alignment.json` (see *Adapt the recipe*).

The export is a snapshot of the model Auto Ontology builds over WWI. In its UI, that model is a graph of business terms, such as Customer, Stock Item, Supplier, Order and Buying Group, linked to the tables and columns they describe:

![NVIDIA Auto Ontology's semantic-object view of the Wide World Importers model: green term nodes such as Customer, Invoice, Order, Order Line, Stock Item, Purchase Order, Buying Group, Delivery Method and Person, densely linked. A detail card for the Order term reads "A customer order including its dates, delivery details, comments, and processing metadata" with 7 related terms, 10 attribute columns and 2 SQL attributes.](media/auto-ontology-foundry-iq-grounded-graph/05-auto-ontology-terms.png)

*Screenshot of [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) (Apache-2.0) over the public WWI sample. The converter reads the exported datasets, keys and joins, not these terms, so the counts differ.*

The converter validates the export and the alignment before it writes anything. It refuses to guess: dangling joins, ambiguous aliases or a key column that isn't the table's primary key all stop the conversion. `--check` validates and prints counts only.

```python
def run(*args):
    result = subprocess.run([sys.executable, *map(str, args)], cwd=DATA_DIR, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout

if not (DATA_DIR / "ossie-export.yaml").is_file():
    raise RuntimeError("Generate ossie-export.yaml first; see Generate the Auto Ontology export.")
summary = json.loads(run("ossie_to_owl.py", "ossie-export.yaml", "--output-dir", "ontology",
                         "--grounding-csv", "grounding/wwi-entities.csv"))
print({k: summary[k] for k in ("source_model", "class_count", "object_property_count",
                               "row_identity_count", "grounding_row_count", "grounding_name_count")})
```

The extraction ontology keeps 8 classes and 12 relationships: AO's joins between the classes documents mention, plus four document relationships (`raised_by`, `concerns_item`, `governed_by`, `resolved_under`). The grounding list carries every name the documents might use, including key strings such as `CustomerID 401`:

```python
import csv

with open(DATA_DIR / "grounding" / "wwi-entities.csv", encoding="utf-8") as handle:
    for row in list(csv.DictReader(handle))[:6]:
        print(f"{row['id']:<40} {row['type']:<11} {row['name']}  |  {row['aliases']}")
```

> **Design choices from measurement.**
>
> - Key-string aliases removed every "CustomerID 1"-style duplicate node: 6 before, 0 after.
> - Document entities are named by code only. A descriptive alias such as "Wingtip delivery complaint" was fuzzy-matched to an unrelated mention and created a false edge.

### Step 2. Build the grounded graph

- **When:** documents name entities that your database identifies by key.
- **What:** grounding binds every extracted mention to a row ID at extraction time, so "Wingtip" and "Wingtip HQ" become one node, `urn:wwi:sales.customers:401`.
- **How to adapt:** pass a different grounding list, or omit `--grounding-index` to build the ungrounded comparison in Step 6.

Every write step prints a plan and a cost estimate, and waits for you to approve that exact plan ID. Run these from the repository root in Bash (WSL or Codespaces on Windows).

**Install the runtimes and connect your resources.** This recipe was verified with an existing Basic Search service, two `StorageV2` accounts (documents and cache) and the model resource from the prerequisites. `discover` prints the `--embedding-*`, `--chat-*` and `--kb-*` flags for the deployments you pick. Find the names to pass to `connect` in the Azure portal (**Resource groups** > your group lists the search service and both storage accounts) or with the Azure CLI:

```bash
az search service list --query "[].{name:name, resourceGroup:resourceGroup}" -o table
az storage account list -g <rg> --query "[].{name:name, kind:kind}" -o table   # two StorageV2 accounts: documents and cache
```

To let the plugin create new resources instead, ask Copilot CLI to "plan new Azure resources for Entity Graph"; both paths end with the same `build_args_file`.

```bash
BOOT="$HOME/.copilot/installed-plugins/azure-skills/foundry-iq-skills/graph/runtime/bootstrap.py"
fiq() { python -I "$BOOT" run "$@"; }
for runtime in entity grounding ontology; do python -I "$BOOT" setup "$runtime"; done

TENANT=$(az account show --query tenantId -o tsv); SUB=$(az account show --query id -o tsv)
fiq entity entity-graph-provision discover --tenant-id "$TENANT" --subscription-id "$SUB"
fiq entity entity-graph-provision connect --tenant-id "$TENANT" --subscription-id "$SUB" \
  --resource-group <rg> --search-name <search> --storage-name <storage> --cache-storage-name <cache-storage> \
  --storage-container wwi-corpus --use-system-identity <flags printed by discover> --json
# If connect returns needs_setup, approve its card, then rerun with connect-apply and the same flags
# plus --plan-id <id> --confirm-writes. A ready result prints build_args_file.
BUILD_ARGS='<build_args_file from connect>'
```

**Build the graph.**

```bash
DATA="$PWD/notebooks/data/auto-ontology-foundry-iq-grounded-graph"
GROUNDING_INDEX='wwi-grounding-1'   # use a new name for every build

# 1. Check the ontology that Step 1 wrote. Expect "ok".
fiq ontology ontology-consume check "$DATA/ontology/wwi-extraction.jsonld" --json

# 2. Inventory the documents.
mkdir -p "$DATA/results/grounded"
fiq entity entity-graph-build inventory --source-kind local_path \
  --source-reference "$DATA/corpus-names" --json > "$DATA/results/grounded/manifest.json"

# 3. Plan the build. The plan prints a plan ID and the graph name (ends in -entity-<hash>).
PLAN_FLAGS=(--build-args "$BUILD_ARGS" --source-kind local_path --source-reference "$DATA/corpus-names"
  --source-manifest "$DATA/results/grounded/manifest.json" --build-journal "$DATA/results/grounded/build-journal.json"
  --ontology inline_jsonld --ontology-path "$DATA/ontology/wwi-extraction.jsonld"
  --grounding-index "$GROUNDING_INDEX" --source-description "Synthetic WWI contracts, escalations and supplier notices")
fiq entity entity-graph-build plan "${PLAN_FLAGS[@]}" --json
GRAPH_NAME='<graph name from the plan>'; BUILD_PLAN_ID='<plan ID from the plan>'

# 4. Load the grounding list for that graph. Approve the plan ID it prints.
fiq grounding grounding-build plan --build-args "$BUILD_ARGS" --file "$DATA/grounding/wwi-entities.csv" \
  --format csv --index "$GROUNDING_INDEX" --graph-name "$GRAPH_NAME"
fiq grounding grounding-build apply --build-args "$BUILD_ARGS" --plan-id '<grounding plan ID>'

# 5. Build, verify and publish the graph.
fiq entity entity-graph-build apply "${PLAN_FLAGS[@]}" --plan-id "$BUILD_PLAN_ID" --confirm-writes --wait
fiq entity entity-graph-build verify "${PLAN_FLAGS[@]}" --confirm-writes
fiq entity entity-graph-build publish "${PLAN_FLAGS[@]}"
```

To check what grounding loaded, open the plugin's Knowledge Graph Playground with `fiq entity entity-graph-apps --descriptor <descriptor path that publish prints>` and select **Grounding index**. It lists every canonical entity with the names and key strings that resolve to it:

![Foundry IQ Knowledge Graph Playground, Grounding index tab: 14 canonical entities and 38 reference triples. Each row shows a name, a reference ID such as urn:wwi:sales.customers:401 for Wingtip Toys (Head Office), its type, and the aliases that resolve to it, such as Wingtip, Wingtip HQ and CustomerID 401. Escalations and policies use urn:demo IDs such as urn:demo:escalation:ESC-TS-01.](media/auto-ontology-foundry-iq-grounded-graph/06-grounding-index.png)

*The grounding index for this recipe's names-only build: 14 canonical entities and 38 names, the same rows `wwi-entities.csv` holds.*

`publish` prints the knowledge base it created, named `…-kb-<hash>`. Paste that name into `PLUGIN_KB` in the first line of Step 3's code cell.

### Optional: reproduce the topic graph from Chapter 1

These commands reuse the `fiq` helper, `DATA` and `BUILD_ARGS` from Step 2. They index all 92 passages, build the topic graph and measure coverage:

```bash
mkdir -p "$DATA/results/inbox" && cp "$DATA"/corpus-names/*.md "$DATA"/corpus-inbox/*.md "$DATA/results/inbox/"
fiq entity entity-graph-build inventory --source-kind local_path --source-reference "$DATA/results/inbox" --json > "$DATA/results/inbox-manifest.json"

# 1. Chunk and embed only (no graph extraction): --ontology deferred.
INBOX=(--build-args "$BUILD_ARGS" --source-kind local_path --source-reference "$DATA/results/inbox"
  --source-manifest "$DATA/results/inbox-manifest.json" --build-journal "$DATA/results/inbox-journal.json"
  --ontology deferred --source-description "Synthetic WWI operations inbox")
fiq entity entity-graph-build plan "${INBOX[@]}" --json          # prints the plan ID
fiq entity entity-graph-build apply "${INBOX[@]}" --plan-id '<plan ID>' --confirm-writes --wait
fiq entity entity-graph-build verify "${INBOX[@]}" --confirm-writes
fiq entity entity-graph-build publish "${INBOX[@]}"              # prints the content index, ...-entity-<hash>-index
CONTENT_INDEX='<content index from publish>'

# 2. Build topics over that index. verify prints the generation ID and topic index.
TG=(--state-dir "$DATA/results/topics" --build-args "$BUILD_ARGS" --source-index "$CONTENT_INDEX" --dataset wwi-inbox
  --key-field uid --text-field snippet --source-field blob_url --vector-field snippet_vector)
fiq topicgraph topic-graph-build "${TG[@]}" --json plan --model-endpoint "$AZURE_OPENAI_ENDPOINT" \
  --model-deployment "$AZURE_OPENAI_DEPLOYMENT" --model-name gpt-5.4
fiq topicgraph topic-graph-build --state-dir "$DATA/results/topics" apply --plan-id '<topic plan ID>' --confirm-writes
fiq topicgraph topic-graph-build --state-dir "$DATA/results/topics" --json verify

# 3. Link the content index's vector field to the topic index (Search-level retrieval).
fiq topicgraph topic-graph-build --state-dir "$DATA/results/topics" --json plan-retrieval \
  --generation-id '<generation ID>' --topic-diversity off
fiq topicgraph topic-graph-build --state-dir "$DATA/results/topics" --json configure-retrieval --plan-id '<retrieval plan ID>' --confirm-writes
fiq topicgraph topic-graph-build --state-dir "$DATA/results/topics" --json verify-retrieval --plan-id '<retrieval plan ID>'
```

To measure coverage, run `tools/topic_coverage.py`. It sends six broad questions as top-10 vector queries on the content index, once with `"topicGraph": {"kind": "none"}`, once with `balanced` and once with `diverse` at diversity factor 0.5 (see [Diversify vector query results with a topic graph](https://learn.microsoft.com/azure/search/vector-search-how-to-topic-graph)), and counts the themes in each result set:

```bash
python tools/topic_coverage.py --endpoint "$AZURE_SEARCH_ENDPOINT" --index "$CONTENT_INDEX" \
  --descriptor "$HOME/.entity/descriptors/<content graph name>.json" --out results/topic-coverage.json
```

The questions range from *"What are the main operational problems customers raised in Q2 2016?"* to the VP's own *"Are customer delivery escalations isolated incidents or part of a broader pattern?"*; the full list is in the script.

Each write step shows a card and waits for approval.

### Step 3. Give agents a knowledge base that can do multi-hop

- **When:** agents call the knowledge base over MCP and ask questions that cross more than one relationship.
- **What:** a sibling knowledge base over the same graph that stores the retrieval settings MCP callers can't pass per request.
- **How to adapt:** `tools/agent_kb.py` takes `--effort`, `--max-runtime` and `--graph-instructions`.

The plugin publishes its knowledge base with low reasoning effort. On an earlier build of the same documents, a single retrieval call to that knowledge base failed the multi-hop question in every run: 0 of 2 through the retrieve API and 0 of 3 over MCP. It matched "Wingtip HQ" by exact name and missed the Wingtip branch, and the hydrated graph results overflowed the output budget. An agent that keeps calling can recover (2 of 2 runs still reached SQL), but each extra call costs time and tokens.

MCP callers can't pass per-request settings, so store the fix on a sibling knowledge base over the same graph:

- medium reasoning effort
- a 120-second runtime
- retrieval instructions that tell the planner to search per entity and to filter on IDs when it has them

With these settings, the knowledge base over that earlier build passed 12 of 12 retrieval runs across four question types, and every answer used graph results. On this recipe's names-only documents, the same settings answered 12 of 12, with 11 of 12 answers backed by graph rows (Step 6).

```python
PLUGIN_KB = PLUGIN_KB or ""  # or paste the knowledge base name that publish printed in Step 2
if not PLUGIN_KB:
    raise RuntimeError("Set PLUGIN_KB above to the knowledge base Step 2 published.")
print(run("tools/agent_kb.py", "--endpoint", SEARCH, "--source-kb", PLUGIN_KB, "--name", AGENT_KB,
          "--effort", "medium", "--graph-instructions", "--max-runtime", "120").splitlines()[-1])
```

### Step 4. Call the knowledge base over MCP

- **When:** an agent needs cited evidence that crosses more than one graph relationship, plus the row IDs it will use next.
- **What:** `knowledge_base_retrieve` queries the knowledge base over MCP and returns an answer with cited passages and graph rows.
- **How to adapt:** point the client at your knowledge base, and change its retrieval settings with `tools/agent_kb.py` rather than per request.

The endpoint is `https://<search>.search.windows.net/knowledgebases/<kb>/mcp?api-version=2026-11-01-preview`, with one tool, `knowledge_base_retrieve(query_variants)`. `2026-11-01-preview` is a preview REST API version; see [Call the MCP endpoint](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-retrieve#call-the-mcp-endpoint). The client sends an Entra bearer token for `https://search.azure.com/.default`.

```python
import re
from mcp_agent import open_kb, split_mcp_text

client, tools = await open_kb(SEARCH, AGENT_KB)
try:
    print("Tools:", [t["name"] for t in tools])
    text = await client.retrieve("Which suppliers supply the stock items involved in delivery escalations "
                                 "from Tailspin HQ and Wingtip HQ?")
finally:
    await client.__aexit__(None, None, None)

answer, references = split_mcp_text(text)
print(answer)
graph_refs = [r for r in references if str(r.get("uri", "")).startswith("mcp://graphsearch/")]
print(f"{len(references)} references, {len(graph_refs)} from the entity graph")
print("Row IDs in the response:", sorted(set(re.findall(r"urn:wwi:[a-z_.]+:\d+", text))))

assert graph_refs, "No entity-graph references. Use the agent knowledge base from Step 3."
assert "urn:wwi:purchasing.suppliers:12" in text, "The supplier row ID is missing. Check that Step 2 used --grounding-index."
```

The graph rows carry `urn:wwi:purchasing.suppliers:12` and `urn:wwi:warehouse.stockitems:4` and `:5`, the same keys the SQL tables use.

## Chapter 3: Quantify

The knowledge base has returned row IDs. Now the agent hands them to SQL, and you measure which part of the pipeline made that possible.

### Step 5. Chain the row IDs into SQL

- **When:** a knowledge base answer identifies the exact database rows a metric needs.
- **What:** the agent passes canonical row IDs to read-only SQL tools that reject names.
- **How to adapt:** replace the example metrics in `tools/wwi_metrics.py` with your governed queries, and keep row IDs as their only inputs.

Download the public WWI tables at the pinned revision, then run the agent. It has three tools: `kb_retrieve` (the MCP endpoint), `supplier_on_time_rate` and `stock_item_activity`. The SQL tools accept `urn:wwi` IDs only, so the agent must get IDs from Foundry IQ; the system prompt tells it never to guess one. The agent loop calls the [Azure OpenAI chat completions API](https://learn.microsoft.com/rest/api/microsoft-foundry/azureopenai/chat?view=rest-microsoft-foundry-2025-04-01-preview) at version `2025-04-01-preview` with tool calling.

```python
from argparse import Namespace
from mcp_agent import run_agent

print(run("tools/fetch_wwi.py"))
result = await run_agent(Namespace(endpoint=SEARCH, kb=AGENT_KB, aoai=AOAI, aoai_api_version="2025-04-01-preview",
                                   deployment=DEPLOYMENT, question=None, max_turns=8))
for step in result["trace"]:
    print(step["tool"], json.dumps(step["arguments"])[:120])
print("\nChecks:", result["checks"])
print("\n" + result["answer"])

assert all(result["checks"].values()), f"Failed checks: {result['checks']}"
```

Each check is `True` when the agent called the knowledge base first, called both SQL tools with the right row IDs, and named and cited the supplier. The output above is from a live run on December 19, 2026, against the grounded names-only graph; endpoints are redacted. The same chain passed 3 of 3 runs in the measured results.

The agent names The Phone Company as the supplier for both escalated items, then reports 5 of 5 purchase orders on time (`supplier_on_time_rate`; all five are 2013 orders in the WWI sample, too few to judge reliability in general) and 330 and 276 units issued in Q2 2016 (`stock_item_activity`), with a document citation for each escalation.

### Step 6. Measure what each part adds

To isolate grounding, build the same documents a second time without it. Keep the corpus, ontology, models and knowledge-base settings; change only the grounding:

```bash
mkdir -p "$DATA/results/ungrounded"
fiq entity entity-graph-build inventory --source-kind local_path \
  --source-reference "$DATA/corpus-names" --json > "$DATA/results/ungrounded/manifest.json"
PLAIN_FLAGS=(--build-args "$BUILD_ARGS" --source-kind local_path --source-reference "$DATA/corpus-names"
  --source-manifest "$DATA/results/ungrounded/manifest.json" --build-journal "$DATA/results/ungrounded/build-journal.json"
  --ontology inline_jsonld --ontology-path "$DATA/ontology/wwi-extraction.jsonld"
  --source-description "Synthetic WWI contracts, escalations and supplier notices")
fiq entity entity-graph-build plan "${PLAIN_FLAGS[@]}" --json        # no --grounding-index
fiq entity entity-graph-build apply "${PLAIN_FLAGS[@]}" --plan-id '<plan ID>' --confirm-writes --wait
fiq entity entity-graph-build verify "${PLAIN_FLAGS[@]}" --confirm-writes
fiq entity entity-graph-build publish "${PLAIN_FLAGS[@]}"

cd "$DATA"
python tools/agent_kb.py --endpoint "$AZURE_SEARCH_ENDPOINT" --source-kb '<KB from publish>' --name wwi-agent-kb-plain \
  --effort medium --graph-instructions --max-runtime 120
for kb in "$FIQ_AGENT_KB" wwi-agent-kb-plain; do
  python tools/kb_matrix.py --endpoint "$AZURE_SEARCH_ENDPOINT" --kb "$kb" --configs kb-defaults --id-variant --repeats 3 --out "results/matrix-$kb"
  python tools/mcp_agent.py agent --endpoint "$AZURE_SEARCH_ENDPOINT" --kb "$kb" --aoai "$AZURE_OPENAI_ENDPOINT" --repeats 3 --out "results/agent-$kb.json"
done
```

`tools/graph_stats.py` counts grounded nodes and edges for each graph.

| Without grounding | With grounding |
|---|---|
| ![Entity graph built without grounding: 19 entities and 23 relationships, with duplicate nodes such as Wingtip, Wingtip HQ and Wingtip Toys (Head Office).](media/auto-ontology-foundry-iq-grounded-graph/03-graph-without-grounding.png) | ![Entity graph built with grounding: 13 entities and 14 relationships, every entity marked as grounded.](media/auto-ontology-foundry-iq-grounded-graph/04-graph-with-grounding.png) |

The same question set ran against four configurations of the same 20 names-only documents. Each used a knowledge base with medium reasoning effort and a 120-second runtime: 3 document questions × 3 runs, the multi-hop question by name and by ID × 3 runs, and 3 agent runs.

| Same questions, names-only documents | (a) Hybrid retrieval, no graph | (b) Default `schema_org` ontology + grounding | (c) Auto Ontology ontology, no grounding | (d) Auto Ontology ontology + grounding |
|---|---|---|---|---|
| Document questions answered | 9 of 9 | 9 of 9 | 9 of 9 | 9 of 9 |
| Multi-hop question answered | 6 of 6 | 4 of 6 | 6 of 6 | 6 of 6 |
| Answers backed by graph results | 0 of 12 | 8 of 12 | 12 of 12 | 11 of 12 |
| Answers that return the correct row ID | 0 of 6 | 3 of 6 | 0 of 6 | 5 of 6 |
| Agent reaches SQL by row ID | **0 of 3** | **0 of 3** | **0 of 3** | **3 of 3** |

| Graph built from the same documents | Without grounding | With grounding |
|---|---|---|
| Graph nodes for the same facts | 19 (duplicates) | 13 |
| Grounded nodes (SQL row IDs for database entities, `urn:demo:` IDs for escalations and policies) | 0 | 13 of 13 |
| Relationships with both ends grounded | 0 of 23 | 14 of 14 |

**What the numbers say.** Every configuration found the right answer in the documents; on a corpus this small, retrieval alone is enough to read them. The difference is what the agent can do next.
- **(a) and (c):** hybrid retrieval and the ungrounded graph name The Phone Company from the text, then stop. There's no ID to pass to SQL, and the SQL tools refuse names.
- **(b):** grounding still resolved 8 of the 10 database rows under the default ontology, so the agent got the supplier's ID and called the reliability metric in every run. But `schema_org` folded customers, suppliers and buying groups into `Organization` and escalations into `CreativeWork`, with no typed escalation-to-item relationship. The agent never got the stock-item IDs, so it couldn't report the units moved.
- **(d):** the Auto Ontology ontology supplied the business types and relationships (escalation → stock item → supplier), and grounding attached the row IDs. Only the two together completed the chain.

**Ontology effort.** The questions need 6 classes and 6 relationships. The Auto Ontology export supplied 4 of the classes (Customer, BuyingGroup, Supplier, StockItem) and 2 of the relationships (stock item to supplier, customer to buying group), plus Order, Invoice and 6 more joins the questions don't use. The 2 document-only classes and 4 document relationships were added by hand in `alignment.json`. It took two corrections, both measured: key-string aliases such as `CustomerID 401`, and naming document entities by code only. The conversion itself runs in under a second; writing `alignment.json` wasn't timed.

The next cell reads the saved results from the verified runs.

```python
results = json.loads((DATA_DIR / "measured-results.json").read_text(encoding="utf-8"))
for name, row in results["p0_comparison"]["configurations"].items():
    print(f"{name:<44} documents={row['document_questions_pass']:<5} row IDs={row['correct_row_id_names']:<4} "
          f"agent reaches SQL={row['agent_reaches_sql']}")
```

## Chapter 4: Decide

Back to the VP. Here is the answer the evidence supports, with what it can't support stated alongside:

> **Both escalations trace to one supplier.** The Tailspin HQ escalation (ESC-TS-01) concerns the sushi-roll USB drive, and the Wingtip HQ escalation (ESC-WT-01) concerns the hamburger USB drive. Both items are supplied by The Phone Company, `urn:wwi:purchasing.suppliers:12`. *(Documents, through the grounded graph.)*
>
> **Affected customers:** Tailspin Toys (Head Office), customer 1, and Wingtip Toys (Head Office), customer 401. Tailspin's Sylvanite branch, customer 2, isn't involved.
>
> **What the data shows:** The Phone Company received 5 of 5 purchase orders on or before the expected date, and the two items issued 330 and 276 units, 606 in total, in Q2 2016. *(SQL, by row ID.)*

**What this evidence can't tell you.**

- **Current reliability.** The five purchase orders are all from 2013, while the stock movements are from Q2 2016. Five old orders say nothing about how the supplier performs now.
- **Causation.** A shared supplier connects the two escalations; it doesn't prove the supplier caused them. Check delivery dates, carrier records and the escalation details before concluding there's a supplier issue.
- **Coverage.** The documents are synthetic, and the SQL metrics are this recipe's queries over public WWI tables, not certified metrics.

The useful outcome is a sharper next question: *pull The Phone Company's 2016 purchase-order and receipt history for items 4 and 5.* The agent can run that because it holds the row IDs.

### Option A and Option B

| | Option A: reuse the ontology (this recipe) | Option B: also use Auto Ontology's analytics runtime |
|---|---|---|
| What Auto Ontology provides | The exported model: classes, keys, joins and descriptions | The model plus its MCP server and question answering over SQL |
| How SQL runs | Fixed, read-only tools that accept only row IDs | Auto Ontology writes SQL from a natural-language question |
| Scoping to the right rows | Deterministic: the ID is a parameter | The ID goes in the question text; the MCP query tool has no structured entity-key filter, so the generated SQL may not honor it |
| In this recipe | Built and measured | Not covered |

![NVIDIA Auto Ontology chat answering "which products drive the most revenue and highest customer count?" over WWI: it shows the generated SQL, which joins invoice lines, stock items and invoices and groups by product name, and a bar chart titled Top Products by Total Revenue.](media/auto-ontology-foundry-iq-grounded-graph/07-auto-ontology-sql-chat.png)

*Option B in practice: [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) (Apache-2.0) writes and runs SQL for a natural-language question over WWI. This recipe doesn't use it.*

Option B brings Auto Ontology's broader analytics to the agent, at the cost of deterministic scoping: its MCP query tool takes the question as text, so an ID filter is something the model is asked to apply rather than a parameter it must use. Use Option A when a metric must cover exactly the rows Foundry IQ returned; *Next steps* describes how to compare the two.

## Adapt the recipe

| To change | Update |
|---|---|
| Your own database | Export it with NVIDIA Auto Ontology, then list the rows your documents mention in `alignment.json`: `class`, `table`, `key_column`, `key`, `label`, `aliases`. |
| Document-only concepts | `document_classes` and `document_entities` in `alignment.json`. Use `urn:demo:<kind>:<code>` IDs and name entities by their code. |
| How documents write keys | `key_labels` in `alignment.json` (default `<Class>ID`). Turn key aliases off with `--no-key-aliases`. |
| SQL metrics | `tools/wwi_metrics.py`. Keep the tools ID-only so agents can't join by name. |
| Knowledge base behavior | `tools/agent_kb.py` (`--effort`, `--max-runtime`, `--graph-instructions`). |

## Troubleshooting

| Problem | Check |
|---|---|
| "graph_search result was dropped because it did not fit within the configured retrieval output limits" | The request hydrates documents into graph results and overflows `maxOutputSize`. Query the agent knowledge base without document hydration, or raise the output budget. |
| Multi-hop answer covers only one customer | Use the agent knowledge base (medium effort and graph instructions). At low effort the planner matches full names exactly. |
| "graphSearch timed out … during planning" | Raise `retrieveDefaults.maxRuntimeInSeconds` on the knowledge base, and use medium effort. |
| MCP returns 401 or 403 | The caller needs Search Index Data Reader at the Search **service** scope, and the token audience must be `https://search.azure.com`. |
| Entities such as "CustomerID 1" appear as separate ungrounded nodes | Rebuild with key-string aliases (the default). Grounding applies at extraction time, so a new grounding list needs a new build. |
| `grounding-build apply` refuses the index | The plugin won't overwrite an index another plan created. Use a new index name, or `grounding-build align` to re-stamp the graph name. |
| An unrelated mention is grounded to the wrong entity | Remove descriptive aliases from `alignment.json`; keep names, real aliases and codes. |

## Before production

> **Important:** This walkthrough uses synthetic documents over public WWI rows.
>
> - **Grounding decides joins.** A wrong alias creates a wrong edge that looks authoritative. Review `alignment.json` like code, and keep aliases specific.
> - **Search runs as the agent's identity.** The agent can retrieve any document that identity can read in the knowledge base. Use separate knowledge bases or document-level access control for different audiences.
> - **The SQL tools here are examples, not certified metrics.** Route metric questions to your governed semantic layer, and keep its inputs ID-only.
> - **Approval.** The tools are read-only, so the agent calls them without approval. Require approval for any tool that changes data.

## Clean up

Delete the agent knowledge base you created:

```bash
az rest --method delete --resource https://search.azure.com --url "$AZURE_SEARCH_ENDPOINT/knowledgebases/$FIQ_AGENT_KB?api-version=2026-11-01-preview"
```

In PowerShell, use `"$env:AZURE_SEARCH_ENDPOINT/knowledgebases/$env:FIQ_AGENT_KB?api-version=2026-11-01-preview"` as the URL.

The plugin never deletes. Each build and grounding step prints the exact delete command for what it created. Delete the knowledge sources, indexes and grounding indexes from both builds, then the Search service and storage accounts if you created them for this recipe.

## What you built

Each item maps to one of the objectives at the top.

- **Semantic alignment and identity resolution, kept separate.** `ossie_to_owl.py` turned the Auto Ontology export into an 8-class extraction ontology, and `alignment.json` into a grounding list that maps names, aliases and key strings to `urn:wwi` row IDs.
- **A grounded entity graph.** Every node in the names-only build is grounded, 13 of 13, and so are both ends of 14 of 14 relationships. Database entities carry the row ID SQL uses; escalations and policies carry synthetic `urn:demo:` IDs.
- **A knowledge base built for multi-hop over MCP.** Medium effort, a longer runtime and graph-aware instructions took a single retrieval call from failing the multi-hop question to 12 of 12 passing runs.
- **An agent that joins documents to SQL by ID, and a measurement of why.** All four configurations answered the document questions, but only the Auto Ontology ontology plus grounding let the agent reach SQL: 3 of 3 runs, against 0 of 3. A topic graph over a larger inbox found the escalation slice as its own theme.

The reusable pieces are `ossie_to_owl.py`, the `alignment.json` format, `tools/agent_kb.py` and the ID-only tool pattern in `tools/wwi_metrics.py`.

## Next steps

**Future work**

- **Import Ossie models directly.** An Ossie import path in Foundry IQ would replace the converter for the schema half.
- **Maintain grounding from master data.** Generate `alignment.json` from your customer, supplier and product master data instead of writing it by hand, and rebuild when it changes.
- **Enrich the ontology from topics.** Use topic graph themes to suggest candidate classes, such as Escalation or Policy, that the database model lacks.

**Next experiments**

- **Hand-authored ontology.** Compare authoring time and results against an ontology written by hand.
- **Topic graph at scale.** Repeat the discovery measurement on a real document estate, evaluate answer quality as well as theme coverage, and test topic sampling through the knowledge base at higher reasoning effort.
- **Auto Ontology MCP against ID-only SQL.** Run single-key, multi-key, unknown-key and ambiguous-key questions through both, require identical metrics, and inspect every SQL statement Auto Ontology runs.

**Production**

- **Connect a Foundry agent.** Add the knowledge base as an MCP tool on a Foundry agent with `require_approval: never` and the project identity's Search Index Data Reader role.
- **Govern the metrics.** Replace the example SQL with your semantic layer's certified metrics, keyed by the same row IDs.

## References

- [Foundry IQ knowledge bases](https://learn.microsoft.com/azure/search/agentic-retrieval-overview)
- [Knowledge base MCP endpoint](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-mcp)
- [Connect Foundry IQ to an agent](https://learn.microsoft.com/azure/foundry/agents/how-to/foundry-iq-connect)
- [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology)
- [NVIDIA Auto Ontology evaluation data (WWI)](https://github.com/NVIDIA/auto-ontology-eval)
- [Wide World Importers sample database](https://learn.microsoft.com/sql/samples/wide-world-importers-what-is)