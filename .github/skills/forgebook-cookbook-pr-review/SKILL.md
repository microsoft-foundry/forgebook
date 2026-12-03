---
name: forgebook-cookbook-pr-review
description: Reviews Forgebook recipe pull requests for publication readiness. Use for changes to cookbook notebooks, registry entries, authors, tags, or recipe media and data.
---

# Forgebook cookbook pull request review

For pull requests that change a Forgebook recipe, apply the canonical review skill at `.agents/skills/cookbook-review/SKILL.md` and its relevant references. This skill is the Copilot code-review entry point; the canonical skill owns the rubric and detailed guidance.

Review only recipe changes and directly relevant metadata or assets. For a recipe addition or substantive revision, include a publication verdict and the complete rubric scorecard in the review summary. Tie each actionable finding to changed content and state the evidence, reader impact, and specific correction. Suggest replacement wording or code when useful.

Keep the review read-only. Do not edit the pull request. Do not claim a notebook ran unless you executed it; distinguish static review, mechanical validation, and live execution. Leave inline comments only for concrete findings on changed lines, and avoid duplicating the same finding in both the summary and an inline comment.

Do not score unrelated site or infrastructure changes as a recipe. If a PR contains both, limit the cookbook scorecard to the affected recipe and review the other changes under their applicable guidance.
