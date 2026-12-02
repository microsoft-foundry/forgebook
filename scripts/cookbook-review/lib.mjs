// Pure helpers for the automated cookbook review workflow
// (.github/workflows/cookbook-review.yml). Everything here treats pull request
// content and model output as untrusted data: nothing is executed, and model
// text is validated and sanitized before it reaches a PR comment.

export const MARKER = "<!-- forgebook-cookbook-review:auto -->";
export const SCHEMA = "forgebook-cookbook-review/v1";
export const MAX_TARGETS = 3;

// Canonical rubric: .agents/skills/cookbook-review/SKILL.md (11 axes, 105 points).
export const AXES = [
  ["Thesis", 15],
  ["Opinionated defaults", 10],
  ["When / What / How", 10],
  ["Code cell discipline", 10],
  ["Before/after evidence", 15],
  ["Runnability", 15],
  ["Scope", 10],
  ["Dev-to-dev voice", 5],
  ["Failure modes", 5],
  ["Takeaway artifact", 5],
  ["Learning objectives", 5],
];
export const TOTAL_POINTS = AXES.reduce((sum, [, max]) => sum + max, 0);

export const VERDICTS = ["Publish", "Publish after fixes", "Revise and resubmit", "Not ready"];

export function tierFor(total) {
  if (total >= 95) return "Publish";
  if (total >= 79) return "Publish after fixes";
  if (total >= 63) return "Revise and resubmit";
  return "Not ready";
}

const RECIPE_ASSET = /^notebooks\/(?:data|media)\/([a-z0-9]+(?:-[a-z0-9]+)*)\//;

function entriesBySlug(registry) {
  const map = new Map();
  for (const entry of Array.isArray(registry) ? registry : []) {
    if (entry && typeof entry.slug === "string") map.set(entry.slug, entry);
  }
  return map;
}

// Decide which recipes a PR touches: changed notebooks, recipes whose
// data/media folder changed, and recipes whose registry entry changed.
export function selectTargets({ files, baseRegistry, headRegistry }) {
  const head = entriesBySlug(headRegistry);
  const base = entriesBySlug(baseRegistry);
  const byPath = new Map([...head.values()].map((entry) => [entry.path, entry.slug]));
  const targets = new Map();
  const add = (path, slug) => {
    if (typeof path === "string" && path.startsWith("notebooks/") && path.endsWith(".ipynb")) {
      targets.set(path, { path, slug: slug ?? byPath.get(path) ?? null });
    }
  };

  for (const file of files) {
    if (file.status === "removed") continue;
    if (file.filename.endsWith(".ipynb")) {
      add(file.filename);
      continue;
    }
    const asset = RECIPE_ASSET.exec(file.filename);
    if (asset && head.has(asset[1])) add(head.get(asset[1]).path, asset[1]);
  }
  if (files.some((file) => file.filename === "registry.yaml")) {
    for (const [slug, entry] of head) {
      if (JSON.stringify(entry) !== JSON.stringify(base.get(slug))) add(entry.path, slug);
    }
  }
  return [...targets.values()].sort((a, b) => a.path.localeCompare(b.path));
}

function cellSource(cell) {
  return Array.isArray(cell.source) ? cell.source.join("") : String(cell.source ?? "");
}

function truncate(text, max) {
  return text.length <= max ? text : `${text.slice(0, max)}\n[... truncated ${text.length - max} characters ...]`;
}

function outputText(output) {
  if (output.output_type === "stream") return cellSource({ source: output.text });
  if (output.output_type === "error") return `${output.ename}: ${output.evalue}`;
  const data = output.data ?? {};
  if (data["text/plain"]) return cellSource({ source: data["text/plain"] });
  const kinds = Object.keys(data);
  return kinds.length ? `[${kinds.join(", ")} output omitted]` : "";
}

// Render a notebook as plain markdown with numbered cells. Rich outputs are
// summarized so images and HTML never reach the model as markup.
export function renderNotebook(notebook, { maxOutputChars = 1500 } = {}) {
  const cells = Array.isArray(notebook?.cells) ? notebook.cells : [];
  const parts = [];
  cells.forEach((cell, index) => {
    const n = index + 1;
    const source = cellSource(cell);
    if (cell.cell_type === "code") {
      parts.push(`### Cell ${n} (code, execution_count=${cell.execution_count ?? "null"})\n\n~~~~python\n${source}\n~~~~`);
      const outputs = (cell.outputs ?? []).map(outputText).filter(Boolean).join("\n");
      if (outputs) parts.push(`Output of cell ${n}:\n\n~~~~text\n${truncate(outputs, maxOutputChars)}\n~~~~`);
    } else {
      parts.push(`### Cell ${n} (${cell.cell_type})\n\n~~~~markdown\n${source}\n~~~~`);
    }
  });
  return parts.join("\n\n");
}

// Find the last JSON object in the model's reply, preferring fenced blocks.
export function extractJson(text) {
  const candidates = [];
  for (const match of String(text).matchAll(/```(?:json)?\s*\n([\s\S]*?)\n```/g)) candidates.push(match[1]);
  const first = text.indexOf("{");
  const last = text.lastIndexOf("}");
  if (first !== -1 && last > first) candidates.push(text.slice(first, last + 1));
  for (const candidate of candidates.reverse()) {
    try {
      return JSON.parse(candidate);
    } catch {
      // try the next candidate
    }
  }
  throw new Error("Model response did not contain a parseable JSON object");
}

const isText = (value) => typeof value === "string" && value.trim().length > 0;

export function validateReview(review, targets) {
  const errors = [];
  if (review?.schema !== SCHEMA) errors.push(`schema must be ${SCHEMA}`);
  const recipes = Array.isArray(review?.recipes) ? review.recipes : [];
  const expected = targets.map((target) => target.path).sort();
  const actual = recipes.map((recipe) => recipe?.notebook).sort();
  if (JSON.stringify(expected) !== JSON.stringify(actual)) {
    errors.push(`recipes must cover exactly ${expected.join(", ")}; got ${actual.join(", ") || "none"}`);
  }

  recipes.forEach((recipe, i) => {
    const at = `recipes[${i}]`;
    for (const key of ["hypothesis", "success_criterion", "confidence_reason", "verdict_reason", "praise"]) {
      if (!isText(recipe?.[key])) errors.push(`${at}.${key} is required`);
    }
    if (!["high", "medium", "low"].includes(recipe?.confidence)) errors.push(`${at}.confidence must be high, medium, or low`);
    const scores = Array.isArray(recipe?.scores) ? recipe.scores : [];
    if (scores.length !== AXES.length) errors.push(`${at}.scores must have ${AXES.length} axes`);
    let sum = 0;
    AXES.forEach(([axis, max], j) => {
      const score = scores[j];
      if (score?.axis !== axis) errors.push(`${at}.scores[${j}].axis must be "${axis}"`);
      if (score?.max !== max) errors.push(`${at}.scores[${j}].max must be ${max}`);
      if (!Number.isInteger(score?.score) || score.score < 0 || score.score > max) {
        errors.push(`${at}.scores[${j}].score must be an integer from 0 to ${max}`);
      } else {
        sum += score.score;
      }
      if (!isText(score?.notes)) errors.push(`${at}.scores[${j}].notes is required`);
    });
    if (recipe?.total !== sum) errors.push(`${at}.total must equal the axis sum (${sum})`);
    const tier = tierFor(sum);
    const overridden = tier === "Publish" && isText(recipe?.publish_override);
    const allowed = overridden ? VERDICTS.slice(1) : [tier];
    if (!allowed.includes(recipe?.verdict)) errors.push(`${at}.verdict must be ${allowed.join(" or ")} for ${sum}/${TOTAL_POINTS}`);

    for (const [list, severities, fields] of [
      ["required_fixes", ["Critical", "Required"], ["location", "finding", "impact", "fix"]],
      ["advisory", ["Optional", "Nit"], ["location", "finding", "fix"]],
    ]) {
      if (!Array.isArray(recipe?.[list])) {
        errors.push(`${at}.${list} must be an array`);
        continue;
      }
      recipe[list].forEach((item, k) => {
        if (!severities.includes(item?.severity)) errors.push(`${at}.${list}[${k}].severity must be ${severities.join(" or ")}`);
        for (const field of fields) if (!isText(item?.[field])) errors.push(`${at}.${list}[${k}].${field} is required`);
      });
    }
  });
  return errors;
}

// Untrusted text (model output, PR paths, registry values, health-check
// evidence) is rendered as a single line of inline GitHub Markdown. Instead of
// filtering bad patterns, every character that could start HTML, a comment,
// a Markdown escape, or a table cell boundary is encoded as an HTML entity, so
// the report marker cannot be forged and table rows cannot be split. Entities
// are decoded by GitHub's renderer, so the reader sees the original text.
const PROSE_ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\\": "&#92;", "|": "&#124;" };
const LITERAL_ENTITIES = {
  ...PROSE_ENTITIES,
  "`": "&#96;",
  "*": "&#42;",
  _: "&#95;",
  "~": "&#126;",
  "[": "&#91;",
  "]": "&#93;",
  $: "&#36;",
  "@": "&#64;",
};

const noMentions = (text) => text.replace(/(^|[^\w])@(?=[A-Za-z0-9-])/g, "$1@\u200b");
const escapeProse = (text) => noMentions(text.replace(/[&<>\\|]/g, (ch) => PROSE_ENTITIES[ch]));
const escapeLiteral = (text) => text.replace(/[&<>\\|`*_~[\]$@]/g, (ch) => LITERAL_ENTITIES[ch]);

// Render untrusted text as literal monospace. Content is fully entity-encoded,
// so Markdown inside it is not interpreted.
export function code(value, max = 300) {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  return `<code>${escapeLiteral(text.length > max ? `${text.slice(0, max)}…` : text)}</code>`;
}

// Keep the model's `code spans` readable: CommonMark spans (a backtick run
// closed by a run of the same length) become <code> elements with literal
// content; everything else is escaped prose. Unmatched backticks are literal.
function inlineMarkdown(text) {
  let out = "";
  let i = 0;
  while (i < text.length) {
    if (text[i] !== "`") {
      const next = text.indexOf("`", i);
      const end = next === -1 ? text.length : next;
      out += escapeProse(text.slice(i, end));
      i = end;
      continue;
    }
    let n = 0;
    while (text[i + n] === "`") n += 1;
    let close = -1;
    for (let j = text.indexOf("`", i + n); j !== -1; ) {
      let m = 0;
      while (text[j + m] === "`") m += 1;
      if (m === n) {
        close = j;
        break;
      }
      j = text.indexOf("`", j + m);
    }
    if (close === -1) {
      out += "&#96;".repeat(n);
      i += n;
      continue;
    }
    let content = text.slice(i + n, close);
    if (content.length > 2 && content.startsWith(" ") && content.endsWith(" ") && content.trim()) content = content.slice(1, -1);
    out += `<code>${escapeLiteral(content)}</code>`;
    i = close + n;
  }
  return out;
}

// Neutralize untrusted text for a PR comment: one line (no new blocks or
// headings), no raw HTML or comments, no Markdown escapes, no table-cell
// breaks, no notifying @mentions, bounded length.
export function sanitize(value, max = 2000) {
  let text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (text.length > max) text = `${text.slice(0, max)}…`;
  return inlineMarkdown(text);
}

const cellText = sanitize;

function renderMechanical(target) {
  const health = target.health;
  if (!health || !Array.isArray(health.checks)) {
    return "| Static health check | not run | Health check output unavailable |";
  }
  const rows = health.checks.map(
    (check) => `| ${code(check.name, 80)} | ${check.passed ? "pass" : "fail"} (${cellText(check.severity, 20)}) | ${cellText(check.evidence, 300)} |`,
  );
  for (const warning of health.warnings ?? []) rows.push(`| warning | note | ${cellText(warning, 300)} |`);
  return rows.join("\n");
}

function renderRecipe(recipe, target, ctx) {
  const segment = (part) => encodeURIComponent(part).replace(/[!'()*]/g, (ch) => `%${ch.charCodeAt(0).toString(16).toUpperCase()}`);
  const link = `https://github.com/${ctx.repo}/blob/${ctx.headSha}/${target.path.split("/").map(segment).join("/")}`;
  const lines = [
    `### [${code(target.path)}](${link})${target.slug ? ` (slug ${code(target.slug, 100)})` : ""}`,
    "",
    `**Verdict: ${recipe.verdict}, ${recipe.total}/${TOTAL_POINTS}.** ${sanitize(recipe.verdict_reason, 600)}`,
  ];
  if (isText(recipe.publish_override)) lines.push("", `Publish override: ${sanitize(recipe.publish_override, 600)}`);
  lines.push(
    "",
    `- **Hypothesis:** ${sanitize(recipe.hypothesis, 600)}`,
    `- **Success criterion:** ${sanitize(recipe.success_criterion, 600)}`,
    `- **Confidence:** ${recipe.confidence}. ${sanitize(recipe.confidence_reason, 600)}`,
  );
  for (const assumption of (recipe.assumptions ?? []).slice(0, 8)) lines.push(`- **Assumption:** ${sanitize(assumption, 400)}`);

  lines.push("", "#### Required fixes", "");
  if (recipe.required_fixes.length === 0) lines.push("None found.");
  recipe.required_fixes.slice(0, 15).forEach((fix, i) => {
    lines.push(
      `${i + 1}. **${fix.severity}: ${sanitize(fix.location, 200)}.** ${sanitize(fix.finding, 1200)}`,
      `   - Impact: ${sanitize(fix.impact, 800)}`,
      `   - Fix: ${sanitize(fix.fix, 1500)}`,
    );
  });

  lines.push("", "#### Scorecard", "", "| Axis | Score | Notes |", "|---|---:|---|");
  for (const score of recipe.scores) lines.push(`| ${score.axis} | ${score.score}/${score.max} | ${cellText(score.notes, 600)} |`);
  lines.push(`| **Total** | **${recipe.total}/${TOTAL_POINTS}** | |`);

  lines.push(
    "",
    "#### Mechanical checks",
    "",
    "Static inspection of the notebook file at the assessed head. Registry, author, and tag validation run in the **Preview PR** workflow. The notebook was not executed.",
    "",
    "| Check | Result | Evidence |",
    "|---|---|---|",
    renderMechanical(target),
  );

  if (recipe.advisory.length) {
    lines.push("", "#### Advisory", "");
    for (const note of recipe.advisory.slice(0, 15)) {
      lines.push(`- **${note.severity}: ${sanitize(note.location, 200)}.** ${sanitize(note.finding, 800)} ${sanitize(note.fix, 800)}`);
    }
  }
  lines.push("", `**Keep:** ${sanitize(recipe.praise, 800)}`);
  return lines.join("\n");
}

function header(ctx) {
  return [
    MARKER,
    `<!-- head=${ctx.headSha} -->`,
    "## Automated cookbook review",
    "",
    `> [!NOTE]\n> Generated by the [Cookbook review workflow](${ctx.runUrl}) using GitHub Copilot and the canonical rubric in \`.agents/skills/cookbook-review/\` (11 axes, ${TOTAL_POINTS} points). It is advisory, read-only, and not a maintainer approval. Assessed head: \`${ctx.headSha}\`. If the pull request head differs, this report is stale.`,
  ];
}

export function renderComment(review, targets, ctx) {
  const byPath = new Map(targets.map((target) => [target.path, target]));
  const sections = review.recipes.map((recipe) => renderRecipe(recipe, byPath.get(recipe.notebook), ctx));
  const footer = `<sub>Model: ${sanitize(ctx.model || "Copilot CLI default", 80)}. Static review of PR content only; no notebook or PR code was executed. Re-run from the Actions tab with the PR number.</sub>`;
  return [...header(ctx), "", sections.join("\n\n---\n\n"), "", footer].join("\n").slice(0, 65000);
}

export function renderFailure(reason, ctx) {
  return [
    ...header(ctx),
    "",
    `**Automatic grading failed. No score was produced for this head.** ${sanitize(reason, 1500)}`,
    "",
    `See the [workflow run](${ctx.runUrl}) for details, or run the cookbook-review skill manually.`,
  ].join("\n");
}

export function statusFor(review) {
  const summary = review.recipes.map((recipe) => `${recipe.verdict} ${recipe.total}/${TOTAL_POINTS}`).join("; ");
  return { state: "success", description: `Graded: ${summary}`.slice(0, 140) };
}
