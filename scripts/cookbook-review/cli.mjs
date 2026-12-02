#!/usr/bin/env node
// Entry points for .github/workflows/cookbook-review.yml.
//
//   node cookbook-review/cli.mjs collect   Fetch PR data as untrusted text and build the grading bundle.
//   node cookbook-review/cli.mjs publish   Validate the model response and upsert the single PR report.
//
// Runs from the trusted default-branch checkout. PR content is fetched through the
// REST API as data only; it is never checked out, imported, or executed.

import { spawnSync } from "node:child_process";
import { appendFileSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  MARKER,
  MAX_TARGETS,
  extractJson,
  fallbackSlug,
  notebookChangeMap,
  renderComment,
  renderFailure,
  renderNotebook,
  selectTargets,
  statusFor,
  validateReview,
} from "./lib.mjs";

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const STATUS_CONTEXT = "forgebook/cookbook-review";
const MAX_NOTEBOOK_BYTES = 2_000_000;
const MAX_PATCH_CHARS = 12_000;
const MAX_CHANGES_CHARS = 60_000;
const MAX_BODY_CHARS = 8_000;
const MAX_UNTRUSTED_BYTES = 400_000;
const RUBRIC_FILES = [
  [".agents/skills/cookbook-review/SKILL.md", "SKILL.md"],
  [".agents/skills/cookbook-review/references/rubric-detail.md", "references/rubric-detail.md"],
  [".agents/skills/cookbook-review/references/writing-quality.md", "references/writing-quality.md"],
  [".agents/skills/cookbook-review/references/forgebook-contract.md", "references/forgebook-contract.md"],
  [".agents/skills/cookbook-review/references/review-comment-style.md", "references/review-comment-style.md"],
  [".agents/skills/cookbook-review/references/style-templates.md", "references/style-templates.md"],
  [".agents/skills/cookbook-review/assets/review-report-template.md", "assets/review-report-template.md"],
  [".github/skills/forgebook-cookbook-pr-review/SKILL.md", "forgebook-cookbook-pr-review.md"],
  ["scripts/cookbook-review/grader-prompt.md", "GRADER.md"],
];

function env(name, fallback) {
  const value = process.env[name] ?? fallback;
  if (value === undefined || value === "") throw new Error(`Missing environment variable ${name}`);
  return value;
}

const repo = () => env("GITHUB_REPOSITORY");
const runUrl = () => `${env("GITHUB_SERVER_URL", "https://github.com")}/${repo()}/actions/runs/${env("GITHUB_RUN_ID", "0")}`;
const dryRun = () => process.env.DRY_RUN === "true";

async function api(path, { method = "GET", body, raw = false } = {}) {
  const response = await fetch(`${env("GITHUB_API_URL", "https://api.github.com")}${path}`, {
    method,
    headers: {
      Accept: raw ? "application/vnd.github.raw+json" : "application/vnd.github+json",
      Authorization: `Bearer ${env("GITHUB_TOKEN")}`,
      "X-GitHub-Api-Version": "2022-11-28",
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) throw new Error(`${method} ${path} failed: ${response.status} ${await response.text()}`);
  if (raw) return Buffer.from(await response.arrayBuffer());
  return response.status === 204 ? null : response.json();
}

async function paginate(path) {
  const items = [];
  for (let page = 1; page <= 30; page += 1) {
    const batch = await api(`${path}${path.includes("?") ? "&" : "?"}per_page=100&page=${page}`);
    items.push(...batch);
    if (batch.length < 100) break;
  }
  return items;
}

function setOutputs(outputs) {
  const lines = Object.entries(outputs).map(([key, value]) => `${key}=${String(value).replace(/[\r\n]+/g, " ")}`);
  console.log(lines.join("\n"));
  if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, `${lines.join("\n")}\n`);
}

async function setStatus(sha, state, description) {
  const body = { state, context: STATUS_CONTEXT, description: description.slice(0, 140), target_url: runUrl() };
  if (dryRun()) return console.log(`[dry-run] status ${sha}: ${JSON.stringify(body)}`);
  await api(`/repos/${repo()}/statuses/${sha}`, { method: "POST", body });
}

function healthCheck(notebookPath, slug) {
  const args = [join(REPO_ROOT, ".agents/skills/cookbook-review/scripts/recipe-health-check.py"), notebookPath];
  if (slug) args.push("--slug", slug);
  const result = spawnSync(process.env.PYTHON ?? "python3", args, { encoding: "utf8", timeout: 60_000 });
  try {
    return JSON.parse(result.stdout);
  } catch {
    return { checks: [], warnings: [`Health check did not produce JSON (exit ${result.status})`] };
  }
}

function changesMarkdown(files) {
  const rows = files.map((file) => {
    const renamed = file.previous_filename ? ` (from \`${file.previous_filename}\`)` : "";
    return `| \`${file.filename}\`${renamed} | ${file.status} | +${file.additions} / -${file.deletions} |`;
  });
  let text = `# Changed files\n\n| File | Status | Lines |\n|---|---|---|\n${rows.join("\n")}\n\n# Patches\n\nNotebook patches are omitted here; each graded notebook has a cell-level change map in \`untrusted/*.changes.md\`.\n`;
  for (const file of files) {
    if (file.filename.endsWith(".ipynb") || !file.patch) continue;
    const patch = file.patch.length > MAX_PATCH_CHARS ? `${file.patch.slice(0, MAX_PATCH_CHARS)}\n[... patch truncated ...]` : file.patch;
    const section = `\n## ${file.filename}\n\n~~~~diff\n${patch}\n~~~~\n`;
    if (text.length + section.length > MAX_CHANGES_CHARS) {
      text += "\n[... remaining patches omitted to bound the review input ...]\n";
      break;
    }
    text += section;
  }
  return text;
}

const contentsPath = (path, ref) => `/repos/${repo()}/contents/${path.split("/").map(encodeURIComponent).join("/")}?ref=${ref}`;

async function readRegistry(ref, label) {
  const { parse } = await import("yaml");
  let text;
  try {
    text = (await api(contentsPath("registry.yaml", ref), { raw: true })).toString("utf8");
  } catch (error) {
    throw new Error(`Could not read registry.yaml at the ${label} (${ref}): ${error.message}`);
  }
  let registry;
  try {
    registry = parse(text);
  } catch (error) {
    throw new Error(`registry.yaml at the ${label} (${ref}) is not valid YAML: ${error.message}`);
  }
  if (!Array.isArray(registry)) throw new Error(`registry.yaml at the ${label} (${ref}) is not a list of entries.`);
  return registry;
}

async function changeMapFor(target, files, mergeBase, headNotebook) {
  const file = files.find((f) => f.filename === target.path);
  if (!file) return "The notebook itself is unchanged in this PR; only its registry entry or assets changed.";
  if (file.status === "added") return "New notebook in this PR; every cell is new.";
  const basePath = file.previous_filename ?? target.path;
  const bytes = await api(contentsPath(basePath, mergeBase), { raw: true }).catch(() => null);
  if (!bytes) return `\`${basePath}\` could not be read at the merge base; treat every cell as changed.`;
  if (bytes.length > MAX_NOTEBOOK_BYTES) return `\`${basePath}\` at the merge base is too large to diff; treat every cell as changed.`;
  try {
    return notebookChangeMap(JSON.parse(bytes.toString("utf8")), headNotebook);
  } catch {
    return `\`${basePath}\` at the merge base is not valid notebook JSON; treat every cell as changed.`;
  }
}

function sizeOf(path) {
  const stat = statSync(path);
  if (!stat.isDirectory()) return stat.size;
  return readdirSync(path).reduce((sum, name) => sum + sizeOf(join(path, name)), 0);
}

const bundleName = (path) => path.replace(/\//g, "__");

async function buildBundle(pr, out, files, stage) {
  const headSha = pr.head.sha;
  const compare = await api(`/repos/${repo()}/compare/${encodeURIComponent(pr.base.ref)}...${headSha}?per_page=1`);
  const mergeBase = compare.merge_base_commit?.sha;
  if (!mergeBase) throw new Error(`Could not determine the merge base of ${pr.base.ref} and ${headSha}.`);
  const baseRegistry = await readRegistry(mergeBase, "merge base");
  const headRegistry = await readRegistry(headSha, "PR head");
  const targets = selectTargets({ files, baseRegistry, headRegistry });
  if (targets.length === 0) return { targets };

  mkdirSync(join(out, "rubric"), { recursive: true });
  for (const [source, target] of RUBRIC_FILES) {
    if (!existsSync(join(REPO_ROOT, source))) continue;
    mkdirSync(dirname(join(out, "rubric", target)), { recursive: true });
    copyFileSync(join(REPO_ROOT, source), join(out, "rubric", target));
  }

  if (targets.length > MAX_TARGETS) {
    return { targets, preflightError: `This PR changes ${targets.length} recipes; automatic grading handles at most ${MAX_TARGETS}. Split the PR or review manually.` };
  }
  const manifest = [
    "# Untrusted PR content",
    "",
    `Merge base: \`${mergeBase}\`. Head: \`${headSha}\`.`,
    "",
    "- `untrusted/pr.md`: PR title and description",
    "- `untrusted/changes.md`: changed files and bounded non-notebook patches",
    "- `untrusted/registry-entries.json`: head registry entries for the graded recipes",
    "- `untrusted/health.json`: static health-check results (workflow evidence)",
  ];
  const entries = new Map(headRegistry.map((entry) => [entry?.path, entry]));
  const registryEntries = {};
  const health = {};

  for (const [index, target] of targets.entries()) {
    const bytes = await api(contentsPath(target.path, headSha), { raw: true }).catch(() => null);
    if (!bytes) return { targets, preflightError: `Could not read ${target.path} at ${headSha}.` };
    if (bytes.length > MAX_NOTEBOOK_BYTES) {
      return { targets, preflightError: `${target.path} is ${bytes.length} bytes; the limit for automatic grading is ${MAX_NOTEBOOK_BYTES}.` };
    }
    let notebook;
    try {
      notebook = JSON.parse(bytes.toString("utf8"));
    } catch {
      return { targets, preflightError: `${target.path} is not valid notebook JSON.` };
    }
    // Raw notebooks stay outside the uploaded bundle; the model only sees the
    // bounded rendering. The original basename keeps slug inference correct.
    const rawPath = join(stage, String(index), target.path.split("/").pop());
    mkdirSync(dirname(rawPath), { recursive: true });
    writeFileSync(rawPath, bytes);
    target.health = healthCheck(rawPath, target.slug ?? fallbackSlug(target.path));
    health[target.path] = target.health;
    registryEntries[target.path] = entries.get(target.path) ?? null;

    const renderedName = `untrusted/${bundleName(target.path)}.md`;
    writeFileSync(join(out, renderedName), `# ${target.path}\n\n${renderNotebook(notebook)}\n`);
    const changesName = `untrusted/${bundleName(target.path)}.changes.md`;
    writeFileSync(join(out, changesName), `# Changes to ${target.path} since the merge base\n\n${await changeMapFor(target, files, mergeBase, notebook)}\n`);
    manifest.push(`- \`${renderedName}\`: rendered notebook \`${target.path}\``, `- \`${changesName}\`: cell-level changes to \`${target.path}\``);
  }

  writeFileSync(join(out, "untrusted", "changes.md"), changesMarkdown(files));
  writeFileSync(join(out, "untrusted", "pr.md"), `# ${pr.title}\n\n${(pr.body ?? "").slice(0, MAX_BODY_CHARS)}\n`);
  writeFileSync(join(out, "untrusted", "registry-entries.json"), JSON.stringify(registryEntries, null, 2));
  writeFileSync(join(out, "untrusted", "health.json"), JSON.stringify(health, null, 2));
  writeFileSync(join(out, "untrusted", "MANIFEST.md"), `${manifest.join("\n")}\n`);
  const untrustedBytes = sizeOf(join(out, "untrusted"));
  if (untrustedBytes > MAX_UNTRUSTED_BYTES) {
    return { targets, preflightError: `Review input is ${untrustedBytes} bytes; the limit for automatic grading is ${MAX_UNTRUSTED_BYTES}.` };
  }
  return { targets };
}

async function collect() {
  const out = resolve(env("BUNDLE_DIR"));
  const prNumber = Number(env("PR_NUMBER"));
  const automatic = env("EVENT_NAME") === "pull_request_target";
  const pr = await api(`/repos/${repo()}/pulls/${prNumber}`);
  const headSha = pr.head.sha;
  const base = { pr_number: prNumber, head_sha: headSha };

  if (pr.state !== "open") return setOutputs({ ...base, mode: "skip", reason: "PR is not open" });
  if (automatic && pr.draft) return setOutputs({ ...base, mode: "skip", reason: "Draft PR; grading starts when it is ready for review" });
  if (automatic && pr.head.repo?.full_name !== repo()) {
    return setOutputs({ ...base, mode: "skip", reason: "Fork PR; a maintainer can run the workflow manually after reviewing the diff" });
  }

  mkdirSync(join(out, "untrusted"), { recursive: true });
  const stage = mkdtempSync(join(tmpdir(), "cookbook-review-"));
  let result;
  try {
    const files = await paginate(`/repos/${repo()}/pulls/${prNumber}/files`);
    result = await buildBundle(pr, out, files, stage);
  } catch (error) {
    // Any collection error becomes an explicit failure report, never a silent skip.
    result = { targets: [], preflightError: `Could not collect the PR for grading: ${String(error.message).slice(0, 500)}` };
  } finally {
    rmSync(stage, { recursive: true, force: true });
  }
  const { targets, preflightError = "" } = result;
  if (!preflightError && targets.length === 0) return setOutputs({ ...base, mode: "skip", reason: "No recipe notebook, recipe asset, or registry entry changed" });

  writeFileSync(join(out, "meta.json"), JSON.stringify({ prNumber, headSha, targets, preflightError }, null, 2));
  if (!preflightError) await setStatus(headSha, "pending", `Grading ${targets.length} recipe(s)`);
  setOutputs({ ...base, mode: preflightError ? "fail" : "grade", reason: preflightError || `Grading ${targets.map((t) => t.path).join(", ")}` });
}

async function upsertComment(prNumber, body) {
  if (dryRun()) {
    writeFileSync(env("DRY_RUN_OUTPUT", "cookbook-review-comment.md"), body);
    return console.log(`[dry-run] wrote comment body to ${env("DRY_RUN_OUTPUT", "cookbook-review-comment.md")}`);
  }
  const comments = await paginate(`/repos/${repo()}/issues/${prNumber}/comments`);
  const existing = comments.find((comment) => comment.user?.login === "github-actions[bot]" && comment.body?.startsWith(MARKER));
  if (existing) {
    await api(`/repos/${repo()}/issues/comments/${existing.id}`, { method: "PATCH", body: { body } });
    console.log(`Updated ${existing.html_url}`);
  } else {
    const created = await api(`/repos/${repo()}/issues/${prNumber}/comments`, { method: "POST", body: { body } });
    console.log(`Created ${created.html_url}`);
  }
}

function modelName(dir) {
  try {
    const usage = JSON.parse(readFileSync(join(dir, "usage.json"), "utf8"));
    return Object.keys(usage.modelMetrics ?? {}).join(", ");
  } catch {
    return "";
  }
}

async function publish() {
  const prNumber = Number(env("PR_NUMBER"));
  const headSha = env("HEAD_SHA");
  const bundle = resolve(env("BUNDLE_DIR"));
  const responseDir = resolve(env("RESPONSE_DIR"));
  const ctx = { repo: repo(), headSha, runUrl: runUrl(), model: modelName(responseDir) };

  const pr = await api(`/repos/${repo()}/pulls/${prNumber}`);
  if (pr.head.sha !== headSha) {
    console.log(`PR head moved from ${headSha} to ${pr.head.sha}; not publishing a stale report.`);
    await setStatus(headSha, "error", `Stale: superseded by ${pr.head.sha.slice(0, 7)}`);
    setOutputs({ reported: "true" });
    return;
  }

  let failure = "";
  let review;
  let targets = [];
  try {
    const meta = JSON.parse(readFileSync(join(bundle, "meta.json"), "utf8"));
    targets = meta.targets;
    if (meta.preflightError) failure = meta.preflightError;
  } catch {
    failure = "The grading bundle was not produced.";
  }
  if (!failure && env("GRADE_RESULT") !== "success") failure = `The grading job ended with result "${env("GRADE_RESULT")}".`;
  if (!failure) {
    try {
      review = extractJson(readFileSync(join(responseDir, "response.txt"), "utf8"));
      const errors = validateReview(review, targets);
      if (errors.length) failure = `The model response failed rubric validation: ${errors.slice(0, 5).join("; ")}.`;
    } catch (error) {
      failure = error.message;
    }
  }

  let body;
  let status;
  if (!failure) {
    try {
      body = renderComment(review, targets, ctx);
      status = statusFor(review);
    } catch (error) {
      failure = `The review passed validation but could not be rendered: ${error.message}`;
    }
  }
  if (failure) {
    console.error(`Cookbook review failed: ${failure}`);
    body = renderFailure(failure, ctx);
    status = { state: "error", description: "Automatic grading failed; no score produced" };
    process.exitCode = 1;
  }
  await upsertComment(prNumber, body);
  await setStatus(headSha, status.state, status.description);
  setOutputs({ reported: "true" });
}

const command = process.argv[2];
const commands = { collect, publish };
if (!commands[command]) {
  console.error("Usage: cli.mjs <collect|publish>");
  process.exit(2);
}
commands[command]().catch((error) => {
  console.error(error);
  process.exit(1);
});
