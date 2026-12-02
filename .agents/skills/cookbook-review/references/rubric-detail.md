# Cookbook Review Rubric

Use this rubric to judge whether a Forgebook recipe is a skill-grade runnable lesson.

## 1. Thesis

Pass when the first paragraph names:

- the problem,
- the intended reader,
- the transferable pattern being taught.

Strong thesis:

> This recipe shows application developers how to turn traces into an agent improvement loop: collect failures, convert them into evals, and use the results to decide what to change next.

Weak thesis:

> This notebook demonstrates the Azure AI Foundry SDK.

The first sentence should lead with the reader's task, problem, or outcome. A "This recipe shows/teaches..." frame is acceptable when the same sentence names concrete value: who acts, what they do, and what they gain or decide. Judge the information, not the phrase.

Acceptable:

> This recipe shows application developers how to turn failed traces into eval cases so they can tell whether a prompt change helped.

Weak:

> This recipe teaches you about tracing and evaluations in Microsoft Foundry. Traces help you debug agents, and evaluations measure quality.

Red flags:

- The opening starts with product background.
- The title is doing all the work.
- The reader cannot predict the conclusion from the intro.
- The first sentence is a generic frame ("This recipe teaches/shows/covers...") and the concrete problem or outcome appears only later.

## 2. Opinionated defaults

Pass when the recipe makes at least one explicit recommendation and gives a short reason.

Look for:

- "Use X as the default because..."
- "Prefer X over Y when..."
- "Keep Y only for..."
- "Avoid Z unless..."

Fail when the recipe only says "you can use X or Y depending on your needs" without helping the reader choose.

## 3. When / What / How triad

Each technique should be wrapped in:

```markdown
**When to use:** the symptom or scenario
**What it does:** the mechanism in one sentence
**How to adapt:** the knob the reader can turn
```

The triad turns features into reusable skills. Use it for sections that teach a pattern, not for boilerplate setup.

## 4. Code cell discipline

Every code cell should earn its place with:

- a directive before the cell,
- code that is as small as the lesson allows,
- nearby explanation of the important lever,
- visible output, saved artifact, or a reason no output is expected.

Red flags:

- Bare code cells with no surrounding prose.
- Helper setup mixed with business logic.
- Long cells that teach multiple concepts.
- Empty outputs after cells that should produce visible evidence.
- Broad `try/except` blocks that hide failures from readers.

## 5. Before/after evidence

Pass when at least 80% of substantive techniques show paired evidence:

- input image -> output image,
- failing behavior -> fixed behavior,
- baseline metric -> improved metric,
- raw trace -> labeled failure,
- unoptimized prompt -> improved prompt,
- before config -> after config.

Evidence is the recipe's currency. Without before/after evidence, the reader cannot calibrate whether the technique is worth adopting.

## 6. Runnability

Pass when the recipe states:

- required environment variables and API keys,
- runtime and cost estimate,
- one-line dependency setup,
- whether live services are required,
- any cached fallback or sample data behavior,
- cells run top-to-bottom in a clean environment.

### Prerequisite review

Review the whole setup, not the length or format of the prerequisite section:

- State what readers need before they start: the relevant account, resources, deployments, region constraints, minimum confirmed permissions and scope, environment, and required configuration or credential names. Keep material security warnings, estimated runtime, and cost or billing information visible.
- Flag exhaustive portal click paths, unrelated setup, and installation or authentication instructions repeated in both prerequisites and setup cells. Recommend concise requirements and links to specific first-party account, resource, or access setup guides. Keep recipe-specific instructions and any necessary steps that the linked guide does not cover.
- Put dependency installation, configuration, and authentication in early setup steps close to first use, but before any dependent action or cell. State required inputs and manual actions before the reader needs them; do not hide them behind a link or assume they were already done.
- Do not impose a fixed bullet count or require a table. Brevity must not remove requirements, risks, or steps needed to run the recipe.

Check these four details explicitly:

- **Repository-path consistency:** compare prerequisites with the Forgebook README and landing-page clone instructions. For notebooks and assets shipped in that clone, flag "download the notebook" and separate `media/` or `data/` download steps. Use the existing repository-relative paths instead. Keep justified downloads for external inputs or files not shipped in the repo; do not assume an asset is included without checking.
- **Region identifiers:** when access depends on region, list the exact Azure region IDs alongside any display names, with a link to the applicable first-party model/service availability source. `eastus` and `swedencentral` illustrate the identifier format, not a supported-region list for any particular model. Do not infer model support from a general Azure region list. Resolve unconfirmed availability before publishing and track it in PR or working notes, not in recipe text.
- **Required-value discovery:** for each required endpoint, key, or deployment value, the setup steps must say where the reader obtains it, with both a portal UI path and a CLI path. Flag setup that gives only one path. Put endpoint formats, API versions, and discovery steps in setup, not in prerequisites. Link the relevant API or SDK reference where the recipe makes that call. An environment variable name alone is not enough. Distinguish the endpoint type the API expects, including a custom Speech endpoint when required; do not substitute a project endpoint. Keep secret values out of the notebook. Confirm discovery steps and references against first-party documentation; in the review, ask the author to supply missing portal labels, commands, or URLs rather than inventing them.
- **Brand taxonomy:** use the full first-party product path when identifying a prerequisite, preserving the model, service, and platform names. Flag invented or shortened product labels such as "MAI region". For example: "A supported Azure region to access MAI-Transcribe-2 from Azure Speech in Microsoft Foundry". This wording does not establish which regions support the model; source that claim separately.

Also check the path to the first successful call:

- **Microsoft Foundry positioning:** present the recipe as the Microsoft Foundry way to use the model or service. Do not presume the reader's environment. Flag wording such as "use an existing resource", "do not create a resource for this recipe", or "no deployment is required" when it assumes setup the reader may not have. State what the reader needs and link the first-party create path.
- **Short prerequisites:** list only what the reader must have before starting. Move value discovery, URL formats, API versions, and how-to detail into setup.
- **Authentication:** where the service supports keys, give an API-key quick start that reads the key from an environment variable and never commits it. Recommend Microsoft Entra ID keyless authentication as the best practice in one short optional step with a first-party link. Do not make Entra ID roles a prerequisite for the first call. If the SDK supports only Entra ID, keep it and link the setup guide.
- **Concepts to first call:** count the concepts a reader must learn before the first successful API call. Flag concepts that the call does not need. Link Microsoft Learn concept and how-to pages instead of explaining them inline.

Treat unclear or obscured prerequisites as Required; broken runnability or unsafe secret handling is Critical. Minor repetition that does not hinder the reader can be Optional.

Critical failures:

- Hidden credentials or hardcoded tenant IDs.
- Missing package installs.
- Unclear model/deployment names.
- Cells depend on state created out of order.
- Notebook requires local files not committed under `notebooks/data/<slug>/` or `notebooks/media/<slug>/`.

Availability and status notes:

- State preview, region, production-support, and SLA status directly, from a first-party source, in reader-facing words. See `writing-quality.md`.
- Keep real limitations. Do not soften or remove a preview, support, or SLA limitation to make the recipe read better.
- If status is unconfirmed, do not guess and do not annotate it in the recipe. Remove the claim from reader text and track it in PR or working notes until a first-party source confirms it.
- Flag internal process language in reader-facing text: "pending owner confirmation" or other pending-status notes, to-do and placeholder text, publication holds, validation notes, and reviewer instructions. Treat this as Required.
- Flag source chronology or disputes ("X announced..., but a later notebook says...") and audit instructions ("verify ... before deployment") left in recipe prose. Treat this as Required: the reader needs the current status, not the reviewer's investigation.

## 7. Scope

Pass when the recipe can be summarized in one sentence starting with "How to...".

Good scope:

> How to evaluate a Foundry agent by turning failed traces into an eval dataset.

Bad scope:

> How to create an agent, add tools, deploy it, monitor it, optimize prompts, and build a dashboard.

Split when:

- the recipe teaches two audiences,
- the setup is longer than the lesson,
- the takeaway artifact is ambiguous,
- a section can be deleted without weakening the core pattern.

## 8. Dev-to-dev voice

Pass when it reads like a senior developer helping another developer:

- direct,
- specific,
- tradeoffs admitted,
- "you" and "we" used naturally,
- no marketing gloss.

Flag corporate or AI-sounding language using `writing-quality.md`.

## 9. Failure modes

Pass when failure modes are first-class content:

```markdown
| Symptom | Likely cause | Fix |
|---|---|---|
| 401 from project client | Wrong credential scope | Run `az login --tenant ...` and confirm project endpoint |
```

Strong recipes name what goes wrong and how to recover. Weak recipes only show the happy path.

## 10. Takeaway artifact

Pass when the reader leaves with something they can lift into their own project:

- prompt skeleton,
- eval dataset schema,
- reusable helper function,
- config template,
- command sequence,
- checklist,
- generated handoff file.

Fail when the only artifact is "the whole notebook."

## 11. Learning objectives

Pass when the introduction states 2-4 specific, actionable learning objectives using action verbs (Build, Implement, Deploy, Evaluate, Configure, Integrate, Optimize); AND the conclusion maps back to each stated objective showing what was accomplished.

Fail when objectives are missing, vague ("Learn about agents"), feature-focused ("Use the query() function"), or the conclusion doesn't reference them.

Good example:

```
**By the end of this recipe, you'll be able to:**
- Build a multi-turn agent using Foundry's agent service with custom tool definitions
- Evaluate agent responses against ground-truth datasets using azure-ai-projects evaluators
- Deploy the agent to a Foundry project endpoint with managed identity authentication
```

Bad example:

```
You will learn how to:
- Use the AIProjectClient
- Set up Azure credentials
- Call the agent API
```

Red flags:

- Objectives use passive or vague verbs ("understand", "learn about", "explore").
- Objectives describe SDK surface area instead of transferable skills.
- More than four objectives (signals scope creep).
- Conclusion omits objectives or introduces unannounced outcomes.
- Objectives are buried after setup cells instead of appearing in the introduction.

## Formatting hierarchy (advisory; not a scored axis)

Use formatting to make a notebook easier to scan and run, not to make every important-sounding phrase compete for attention. Treat this as suggestive author feedback, not a set of quotas: peer cookbooks can help calibrate choices, but their formatting counts are not pass/fail thresholds.

- **Bold:** Reserve bold for UI labels when required by the style guide and for a small number of useful scan anchors. If a paragraph or instruction block has many bold phrases, suggest keeping emphasis on the controls or terms readers need to find.
- **Inline code:** Use backticks for identifiers, file paths, commands, and API event names readers may need to recognize or copy. Prefer ordinary prose for numbers, units, booleans, transcript excerpts, and other values that are not code.
- **Links:** Put links where readers need them: prerequisites and setup links with setup instructions, source links alongside the claims they support, and avoid linking the same destination repeatedly when one clear link is enough. Prefer descriptive link text over raw URLs.

Give specific, optional feedback. Do not fail or downgrade a recipe for a raw count of bold spans, links, or inline code; focus on whether formatting helps readers scan, understand, and act.

## Severity guidance

| Severity | Use for |
|---|---|
| Critical | Cannot publish: broken runnability, missing thesis, unsafe secret handling, invalid registry metadata |
| Required | Should fix before publish: missing evidence, unclear prerequisites, no failure modes, missing learning objectives mapping, unclear or unconfirmed availability status, source chronology, audit instructions, or internal placeholder text in reader prose |
| Optional | Improves quality but does not block publication |
| Nit | Minor phrasing, formatting, or polish |
| Praise | A specific thing worth keeping |

## Anti-rationalization table

| Rationalization | Reality |
|---|---|
| "The code is the thesis." | Code shows what. A thesis explains why this pattern matters. |
| "The defaults are obvious." | Obvious to the author is not obvious to the reader. State the recommendation. |
| "The output proves it worked." | Output without a before state does not prove the technique improved anything. |
| "It runs on my machine." | Runnability means a clean reader environment, not author state. |
| "It is comprehensive." | Comprehensive often means unfocused. One recipe, one transferable pattern. |
| "The notebook is the artifact." | A notebook is a lesson. The artifact is what the reader copies into their project. |
