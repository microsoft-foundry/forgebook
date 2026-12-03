---
name: cookbook-review
description: Review Microsoft Foundry Forgebook cookbook notebooks for quality, correctness, developer experience, and publication readiness. Use this whenever the user asks to review a notebook, judge a recipe, audit a cookbook entry, check registry.yaml metadata, assess whether a Foundry example is ready to publish, remove AI-sounding cookbook prose, or improve a tutorial/recipe before submission. Triggers on "review this notebook", "is this recipe good", "cookbook quality", "Forgebook review", "check my Foundry notebook", "ready to publish", "audit this recipe", and similar requests even when the user does not explicitly say "skill" or "rubric".
compatibility: Works best in the Forgebook repository with file-read access and Python 3.10+ available for optional health checks.
---

# Cookbook Review Skill

Review Forgebook recipes as runnable lessons, not as API demos. A good recipe teaches one transferable Microsoft Foundry pattern with a thesis, evidence, and a takeaway artifact the reader can reuse tomorrow.

Use this skill in read-only review mode by default. Do not edit notebooks or registry files unless the user explicitly asks you to apply fixes.

## Review contract

Every review should answer:

1. Can the reader run this top-to-bottom?
2. Can the reader tell what pattern they are learning in the first 30 seconds?
3. Does the recipe teach one reusable decision, or does it drift into a feature tour?
4. Is there evidence that the technique worked?
5. Does the reader leave with a copyable artifact, template, command, or pattern?

Load references only when the review needs them:

| Need | Read |
|---|---|
| Before scoring any recipe | `references/rubric-detail.md` |
| When assessing or suggesting notebook structure | `references/style-templates.md` |
| For registry, author, tag, media, or notebook-path checks | `references/forgebook-contract.md` |
| For voice, openings, prerequisites, or availability/status prose | `references/writing-quality.md` |
| Before writing or posting findings | `references/review-comment-style.md` |
| For a full publication-readiness report | `assets/review-report-template.md` |

## Intake

Start by identifying the review target:

- **Notebook review**: a `.ipynb` file, notebook diff, or rendered notebook page.
- **Registry review**: a `registry.yaml` entry or cookbook metadata.
- **Publication review**: full PR/content readiness, including notebook, registry, authors, tags, media/data paths, and narrative quality.
- **Writing-only review**: prose voice, AI-isms, structure, and clarity.

If the user did not specify scope, assume **publication review** for new recipes and **changed-content review** for PR diffs.

Before scoring, state a short hypothesis:

```text
Hypothesis: This is a [quickstart/tutorial/deep-dive/demo/reference] for [beginner/intermediate/expert] readers.
Success criterion: After running it, the reader should be able to [do one concrete thing].
Confidence: [high/medium/low] based on [title/imports/sections/registry entry].
```

Ask at most one clarifying question only if the answer would change the verdict. Otherwise proceed with reasonable assumptions and list them in the report.

## Copilot pull request reviews

When reviewing a pull request, scope the cookbook assessment to added or materially changed recipes and their directly relevant registry entries, metadata, media, and data. Do not assign a recipe score to unrelated site, infrastructure, or tooling changes.

For each added or materially changed recipe, include a concise review summary with:

- A publication verdict and the weighted score out of 105.
- The complete eleven-axis scorecard, with evidence-based notes; mark an axis not applicable only when the changed content genuinely gives no basis to assess it.
- Mechanical checks as pass, fail, or not run. Distinguish static inspection, automated validation, and live notebook execution; never imply execution that did not occur.
- Blocking or required findings before advisory improvements, plus one specific strength worth preserving.

Make findings prescriptive: identify the changed file and cell or passage, explain the reader or correctness impact, and state what to change. Offer replacement prose or code when it clarifies the fix. Post an inline comment only when a concrete finding is anchored to changed lines; avoid duplicate summary and inline comments, speculative issues, and broad style preferences without evidence. Keep the review read-only.

## Workflow

### Phase 1: Mechanical gates

Check the fast, objective rules first. In the Forgebook repository, use the optional script when possible:

```bash
python .agents/skills/cookbook-review/scripts/recipe-health-check.py <notebook.ipynb> --repo-root .
```

Mechanical gates:

- Registry fields are valid when a registry entry is present.
- Notebook path starts with `notebooks/` and ends with `.ipynb`.
- Slug follows `^[a-z0-9]+(?:-[a-z0-9]+)*$`.
- Authors exist in `authors.yaml` with `name` and `title`.
- Tags exist in `tags.yaml`.
- Notebook does not start with `# H1`; the page title comes from `registry.yaml`.
- Notebook contains no site-specific publishing metadata.
- Media references use `media/<slug>/...`; data references use `data/<slug>/...`.
- Code cells are not bare code dumps: each should be introduced by a directive, explained by nearby prose, or produce meaningful output.
- Title is under 60 characters (titles > 60 chars overflow the 2-line card display; suggest a shorter alternative).
- Description is under 200 characters (descriptions > 200 chars overflow the 4-line card display; suggest a tighter alternative).

Treat mechanical failures as high-signal. Do not bury them under style feedback.

### Phase 2: Eleven-axis recipe score

Score against the eleven qualities in `references/rubric-detail.md`. Use the default weights unless the user asks for pass/fail only:

| Axis | Weight |
|---|---:|
| Thesis | 15 |
| Opinionated defaults | 10 |
| When / What / How triad | 10 |
| Code cell discipline | 10 |
| Before/after evidence | 15 |
| Runnability | 15 |
| Scope | 10 |
| Dev-to-dev voice | 5 |
| Failure modes | 5 |
| Takeaway artifact | 5 |
| Learning objectives | 5 |

Verdict tiers:

| Score | Verdict |
|---:|---|
| 95-105 | Publish |
| 79-94 | Publish after fixes |
| 63-78 | Revise and resubmit |
| <63 | Not ready |

Override rule: a recipe with a critical runnability failure, missing thesis, or no reproducible evidence cannot receive "Publish" even if the weighted score is high.

### Phase 3: Adversarial pass

Before finalizing, run a skeptical pass:

- Is the thesis just a feature description?
- Does the first sentence lead with the reader's task, problem, or outcome? A "This recipe teaches/shows..." frame passes only when the same sentence names concrete value.
- Are prerequisites concise and actionable without repeating setup? Keep essential access, environment, security, cost, and runtime information, and check that installation and authentication happen before use.
- Do file instructions match the Forgebook README and landing-page clone workflow? Flag redundant notebook, media, or data downloads for files already in the clone.
- Do region constraints give exact Azure region IDs with a first-party source, and does setup show where to find each required endpoint, key, or deployment value through a portal path and a CLI path, with the API or SDK reference at the call?
- Do prerequisites use the first-party model, service, and platform names rather than invented labels such as "MAI region"? See the prerequisite checks in `references/rubric-detail.md`.
- Does the recipe present the Microsoft Foundry way without presuming the reader's environment ("use an existing resource", "no deployment is required")? Does it keep the first call simple: an API-key quick start where supported, Entra ID recommended in one optional step, and links for concepts the call does not need?
- Are availability, preview, support, or SLA notes direct and from a first-party source? Flag source chronology, disputes, "verify ... before deployment" audit text, and internal placeholders such as "pending owner confirmation" in reader prose. Keep confirmed limitations; remove unconfirmed claims and track them in PR notes.
- Are defaults actually opinionated, or hedged with "you can also"?
- Are outputs committed but not reproducible?
- Is the before/after evidence specific enough to calibrate the improvement?
- Are failure modes named as first-class content?
- Is the takeaway a copyable artifact, or merely "the notebook"?

Use this pass to catch false positives, not to invent issues.

### Phase 4: Report

Use the template in `assets/review-report-template.md`. Keep findings direct and evidence-based:

- Lead with the verdict.
- Separate blockers from advisory improvements.
- Give one finding per bullet.
- For each required fix, include why it matters and what to change.
- Include at least one thing the recipe already does well.

## Modes

Support these scope flags if the user uses them:

- `--registry-only`: validate only registry, authors, tags, slug, and paths.
- `--writing-only`: review thesis, structure, voice, AI-isms, and takeaway artifact.
- `--mechanical-only`: run objective checks and skip subjective scoring.
- `--score-only`: return only scorecard and verdict.
- `--fix-plan`: return a prioritized patch plan without editing files.

## Approval standard

Approve when the recipe clearly increases the cookbook's value and a reader can reproduce the lesson. Do not require perfection. Do not rubber-stamp. The bar is: "Would a Microsoft Foundry engineer share this as the reference example in a teammate's chat?"
