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

// Same rule as infer_slug in recipe-health-check.py, applied to the original
// notebook basename rather than a staged file name.
export function fallbackSlug(path) {
  return String(path).split("/").pop().replace(/\.ipynb$/, "").toLowerCase().replace(/_/g, "-");
}

// Decide which recipes a PR touches: changed notebooks, recipes whose
// data/media folder changed (including deleted or renamed assets), and recipes
// whose registry entry changed. baseRegistry must be read at the merge base.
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
    if (file.filename.endsWith(".ipynb")) {
      if (file.status !== "removed") add(file.filename);
      continue;
    }
    for (const name of [file.filename, file.previous_filename]) {
      const asset = RECIPE_ASSET.exec(name ?? "");
      if (asset && head.has(asset[1])) add(head.get(asset[1]).path, asset[1]);
    }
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

const MAX_DIFF_CELLS = 1_000_000;

// Cell-level change map between the merge-base and head notebook, so required
// fixes on an existing recipe can be scoped to what the PR changed. Cells are
// matched by type and source with an LCS; unmatched runs are reported as
// modified (paired), added, or removed. Head cell numbers match renderNotebook.
export function notebookChangeMap(baseNotebook, headNotebook, { maxChars = 20_000 } = {}) {
  const cells = (nb) => (Array.isArray(nb?.cells) ? nb.cells : []).map((cell) => ({ type: cell.cell_type, source: cellSource(cell) }));
  const a = cells(baseNotebook);
  const b = cells(headNotebook);
  if (a.length * b.length > MAX_DIFF_CELLS) return "Too many cells to diff; review the whole notebook as changed.";
  const same = (x, y) => x.type === y.type && x.source === y.source;
  const lcs = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      lcs[i][j] = same(a[i], b[j]) ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const entries = [];
  let removed = [];
  let added = [];
  const flush = () => {
    const pairs = Math.min(removed.length, added.length);
    for (let k = 0; k < pairs; k += 1) entries.push({ kind: "modified", base: removed[k], head: added[k] });
    for (const i of removed.slice(pairs)) entries.push({ kind: "removed", base: i });
    for (const j of added.slice(pairs)) entries.push({ kind: "added", head: j });
    removed = [];
    added = [];
  };
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && same(a[i], b[j])) {
      flush();
      i += 1;
      j += 1;
    } else if (j >= b.length || (i < a.length && lcs[i + 1][j] >= lcs[i][j + 1])) {
      removed.push(i++);
    } else {
      added.push(j++);
    }
  }
  flush();
  if (entries.length === 0) return "No cell changes against the merge base.";

  const block = (cell) => `~~~~${cell.type === "code" ? "python" : "markdown"}\n${truncate(cell.source, 1500)}\n~~~~`;
  const summary = { modified: [], added: [], removed: [] };
  for (const e of entries) summary[e.kind].push(e.kind === "removed" ? `base ${e.base + 1}` : `${e.head + 1}`);
  const lines = [
    `- Modified head cells: ${summary.modified.join(", ") || "none"}`,
    `- Added head cells: ${summary.added.join(", ") || "none"}`,
    `- Removed merge-base cells: ${summary.removed.join(", ") || "none"}`,
    "",
    "Head cell numbers match the rendered notebook. Added cells appear there in full.",
  ];
  let text = lines.join("\n");
  for (const e of entries) {
    let section = "";
    if (e.kind === "modified") section = `\n\n### Cell ${e.head + 1} modified (was merge-base cell ${e.base + 1})\n\nBefore:\n\n${block(a[e.base])}`;
    if (e.kind === "removed") section = `\n\n### Merge-base cell ${e.base + 1} removed\n\n${block(a[e.base])}`;
    if (!section) continue;
    if (text.length + section.length > maxChars) {
      text += "\n\n[... remaining before-cell sources omitted to bound the review input ...]";
      break;
    }
    text += section;
  }
  return text;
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
    if (recipe?.assumptions !== undefined && !(Array.isArray(recipe.assumptions) && recipe.assumptions.every(isText))) {
      errors.push(`${at}.assumptions must be an array of non-empty strings`);
    }
    if (recipe?.publish_override !== undefined && typeof recipe.publish_override !== "string") {
      errors.push(`${at}.publish_override must be a string`);
    }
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
  return inlineMarkdown(clip(String(value ?? "").replace(/\s+/g, " ").trim(), max));
}

// Shorten plain text before encoding, preferring a word boundary and never
// splitting a surrogate pair.
function clip(text, max) {
  if (text.length <= max) return text;
  let end = max;
  const space = text.lastIndexOf(" ", max);
  if (space > max * 0.8) end = space;
  else if (/[\uD800-\uDBFF]/.test(text[end - 1])) end -= 1;
  return `${text.slice(0, end).trimEnd()}…`;
}

const cellText = sanitize;

function renderMechanical(target, max = 300) {
  const health = target.health;
  if (!health || !Array.isArray(health.checks)) {
    return "| Static health check | not run | Health check output unavailable |";
  }
  const rows = health.checks.map(
    (check) => `| ${code(check.name, 80)} | ${check.passed ? "pass" : "fail"} (${cellText(check.severity, 20)}) | ${cellText(check.evidence, max)} |`,
  );
  for (const warning of health.warnings ?? []) rows.push(`| warning | note | ${cellText(warning, max)} |`);
  return rows.join("\n");
}

function renderRecipe(recipe, target, ctx, level = RENDER_LEVELS[0]) {
  const n = (max) => Math.max(40, Math.floor(max * level.scale));
  const say = (value, max) => sanitize(value, n(max));
  const omitted = (count, what) => (count > 0 ? [`_${count} more ${what} omitted to fit the comment limit._`] : []);
  const segment = (part) => encodeURIComponent(part).replace(/[!'()*]/g, (ch) => `%${ch.charCodeAt(0).toString(16).toUpperCase()}`);
  const link = `https://github.com/${ctx.repo}/blob/${ctx.headSha}/${target.path.split("/").map(segment).join("/")}`;
  const lines = [
    `### [${code(target.path)}](${link})${target.slug ? ` (slug ${code(target.slug, 100)})` : ""}`,
    "",
    `**Verdict: ${recipe.verdict}, ${recipe.total}/${TOTAL_POINTS}.** ${say(recipe.verdict_reason, 600)}`,
  ];
  if (isText(recipe.publish_override)) lines.push("", `Publish override: ${say(recipe.publish_override, 600)}`);
  lines.push(
    "",
    `- **Hypothesis:** ${say(recipe.hypothesis, 600)}`,
    `- **Success criterion:** ${say(recipe.success_criterion, 600)}`,
    `- **Confidence:** ${recipe.confidence}. ${say(recipe.confidence_reason, 600)}`,
  );
  const assumptions = recipe.assumptions ?? [];
  for (const assumption of assumptions.slice(0, level.assumptions)) lines.push(`- **Assumption:** ${say(assumption, 400)}`);
  if (assumptions.length > level.assumptions) lines.push(`- ${omitted(assumptions.length - level.assumptions, "assumptions")[0]}`);

  lines.push("", "#### Required fixes", "");
  if (recipe.required_fixes.length === 0) lines.push("None found.");
  const fixes = recipe.required_fixes.slice(0, level.fixes);
  fixes.forEach((fix, i) => {
    lines.push(
      `${i + 1}. **${fix.severity}: ${say(fix.location, 200)}.** ${say(fix.finding, 1200)}`,
      `   - Impact: ${say(fix.impact, 800)}`,
      `   - Fix: ${say(fix.fix, 1500)}`,
    );
  });
  if (recipe.required_fixes.length > fixes.length) lines.push("", ...omitted(recipe.required_fixes.length - fixes.length, "required fixes"));

  lines.push("", "#### Scorecard", "", "| Axis | Score | Notes |", "|---|---:|---|");
  for (const score of recipe.scores) lines.push(`| ${score.axis} | ${score.score}/${score.max} | ${cellText(score.notes, n(600))} |`);
  lines.push(`| **Total** | **${recipe.total}/${TOTAL_POINTS}** | |`);

  lines.push(
    "",
    "#### Mechanical checks",
    "",
    "Static inspection of the notebook file at the assessed head. Registry, author, and tag validation run in the **Preview PR** workflow. The notebook was not executed.",
    "",
    "| Check | Result | Evidence |",
    "|---|---|---|",
    renderMechanical(target, n(300)),
  );

  const advisory = recipe.advisory.slice(0, level.advisory);
  if (recipe.advisory.length) {
    lines.push("", "#### Advisory", "");
    for (const note of advisory) {
      lines.push(`- **${note.severity}: ${say(note.location, 200)}.** ${say(note.finding, 800)} ${say(note.fix, 800)}`);
    }
    if (recipe.advisory.length > advisory.length) {
      if (advisory.length) lines.push("");
      lines.push(...omitted(recipe.advisory.length - advisory.length, "advisory notes"));
    }
  }
  lines.push("", `**Keep:** ${say(recipe.praise, 800)}`);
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

// GitHub rejects comment bodies over 65,536 characters. JavaScript lengths
// count UTF-16 code units, which never undercount characters.
export const COMMENT_LIMIT = 65000;

// Progressively shorter renderings. The verdict, every score, and the first
// required fixes survive every level; prose is abbreviated before items are
// dropped, and advisory notes go before required fixes.
const RENDER_LEVELS = [
  { scale: 1, assumptions: 8, fixes: 15, advisory: 15 },
  { scale: 0.5, assumptions: 8, fixes: 15, advisory: 5 },
  { scale: 0.25, assumptions: 3, fixes: 10, advisory: 0 },
  { scale: 0.1, assumptions: 0, fixes: 5, advisory: 0 },
];

function shortenedNotice(ctx) {
  return `> [!WARNING]\n> This report was shortened to fit GitHub's comment size limit: long notes are abbreviated and lower-priority items are omitted. The complete model response is in the \`cookbook-review-response\` artifact of the [workflow run](${ctx.runUrl}), kept for 3 days.`;
}

// Last resort: keep whole lines only, so no entity, code span, link, or table
// row is split, then drop structure that would be left without content.
function cutAtLine(body, limit) {
  const lines = body.split("\n");
  const kept = [];
  let size = 0;
  for (const line of lines) {
    if (size + line.length + 1 > limit) break;
    kept.push(line);
    size += line.length + 1;
  }
  const dangling = (line) => line === "" || line === "---" || /^#{1,6} /.test(line) || /^\|[-:| ]+\|$/.test(line) || /^\| (Axis|Check) \|/.test(line);
  while (kept.length && dangling(kept[kept.length - 1])) kept.pop();
  return kept.join("\n");
}

export function renderComment(review, targets, ctx, limit = COMMENT_LIMIT) {
  const byPath = new Map(targets.map((target) => [target.path, target]));
  const footer = `<sub>Model: ${sanitize(ctx.model || "Copilot CLI default", 80)}. Static review of PR content only; no notebook or PR code was executed. Re-run from the Actions tab with the PR number.</sub>`;
  const build = (level, notice) => {
    const sections = review.recipes.map((recipe) => renderRecipe(recipe, byPath.get(recipe.notebook), ctx, level));
    return [...header(ctx), ...(notice ? ["", notice] : []), "", sections.join("\n\n---\n\n"), "", footer].join("\n");
  };
  const full = build(RENDER_LEVELS[0]);
  if (full.length <= limit) return full;
  const notice = shortenedNotice(ctx);
  for (const level of RENDER_LEVELS.slice(1)) {
    const body = build(level, notice);
    if (body.length <= limit) return body;
  }
  const ending = `\n\n_Report cut here to fit the comment limit. See the [workflow run](${ctx.runUrl}) for the rest._`;
  return cutAtLine(build(RENDER_LEVELS.at(-1), notice), limit - ending.length) + ending;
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
