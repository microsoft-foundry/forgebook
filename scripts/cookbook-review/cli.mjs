#!/usr/bin/env node
// Entry points for .github/workflows/cookbook-review.yml.
//
//   node cookbook-review/cli.mjs collect   Fetch PR data as untrusted text and build the grading bundle.
//   node cookbook-review/cli.mjs publish   Validate the model response and upsert the single PR report.
//
// Runs from the trusted default-branch checkout. PR content is fetched through the
// REST API as data only; it is never checked out, imported, or executed.

import { spawnSync } from "node:child_process";
import { appendFileSync, copyFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  MARKER,
  MAX_TARGETS,
  extractJson,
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
const MAX_UNTRUSTED_CHARS = 400_000;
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
  const lines = Object.entries(outputs).map(([key, value]) => `${key}=${value}`);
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
  const rows = files.map((file) => `| \`${file.filename}\` | ${file.status} | +${file.additions} / -${file.deletions} |`);
  let text = `# Changed files\n\n| File | Status | Lines |\n|---|---|---|\n${rows.join("\n")}\n\n# Patches\n\nNotebook patches are omitted; see the rendered notebooks.\n`;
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

async function collect() {
  const { parse } = await import("yaml");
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

  const files = await paginate(`/repos/${repo()}/pulls/${prNumber}/files`);
  const baseRegistry = parse(readFileSync(join(REPO_ROOT, "registry.yaml"), "utf8"));
  let headRegistry = [];
  try {
    headRegistry = parse((await api(`/repos/${repo()}/contents/registry.yaml?ref=${headSha}`, { raw: true })).toString("utf8"));
  } catch (error) {
    console.warn(`Could not read registry.yaml at head: ${error.message}`);
  }
  const targets = selectTargets({ files, baseRegistry, headRegistry });
  if (targets.length === 0) return setOutputs({ ...base, mode: "skip", reason: "No recipe notebook, recipe asset, or registry entry changed" });

  mkdirSync(join(out, "untrusted", "notebooks"), { recursive: true });
  mkdirSync(join(out, "rubric"), { recursive: true });
  for (const [source, target] of RUBRIC_FILES) {
    if (!existsSync(join(REPO_ROOT, source))) continue;
    mkdirSync(dirname(join(out, "rubric", target)), { recursive: true });
    copyFileSync(join(REPO_ROOT, source), join(out, "rubric", target));
  }

  let preflightError = targets.length > MAX_TARGETS ? `This PR changes ${targets.length} recipes; automatic grading handles at most ${MAX_TARGETS}. Split the PR or review manually.` : "";
  const manifest = ["# Untrusted PR content", "", "- `untrusted/pr.md`: PR title and description", "- `untrusted/changes.md`: changed files and bounded patches", "- `untrusted/registry-entries.json`: registry entries for the graded recipes", "- `untrusted/health.json`: static health-check results", ""];
  const entries = new Map((Array.isArray(headRegistry) ? headRegistry : []).map((entry) => [entry?.path, entry]));
  const registryEntries = {};
  const health = {};
  let untrustedChars = 0;

  for (const target of preflightError ? [] : targets) {
    const bytes = await api(`/repos/${repo()}/contents/${target.path.split("/").map(encodeURIComponent).join("/")}?ref=${headSha}`, { raw: true }).catch(() => null);
    if (!bytes) {
      preflightError = `Could not read ${target.path} at ${headSha}.`;
      break;
    }
    if (bytes.length > MAX_NOTEBOOK_BYTES) {
      preflightError = `${target.path} is ${bytes.length} bytes; the limit for automatic grading is ${MAX_NOTEBOOK_BYTES}.`;
      break;
    }
    const localPath = join(out, "untrusted", "notebooks", target.path.replace(/\//g, "__"));
    writeFileSync(localPath, bytes);
    let notebook;
    try {
      notebook = JSON.parse(bytes.toString("utf8"));
    } catch {
      preflightError = `${target.path} is not valid notebook JSON.`;
      break;
    }
    const rendered = `# ${target.path}\n\n${renderNotebook(notebook)}\n`;
    const renderedName = `untrusted/${target.path.replace(/\//g, "__")}.md`;
    writeFileSync(join(out, renderedName), rendered);
    untrustedChars += rendered.length;
    manifest.push(`- \`${renderedName}\`: rendered notebook \`${target.path}\``);
    target.health = healthCheck(localPath, target.slug);
    health[target.path] = target.health;
    registryEntries[target.path] = entries.get(target.path) ?? null;
  }

  const changes = changesMarkdown(files);
  const prText = `# ${pr.title}\n\n${(pr.body ?? "").slice(0, MAX_BODY_CHARS)}\n`;
  writeFileSync(join(out, "untrusted", "changes.md"), changes);
  writeFileSync(join(out, "untrusted", "pr.md"), prText);
  writeFileSync(join(out, "untrusted", "registry-entries.json"), JSON.stringify(registryEntries, null, 2));
  writeFileSync(join(out, "untrusted", "health.json"), JSON.stringify(health, null, 2));
  writeFileSync(join(out, "untrusted", "MANIFEST.md"), `${manifest.join("\n")}\n`);
  untrustedChars += changes.length + prText.length;
  if (!preflightError && untrustedChars > MAX_UNTRUSTED_CHARS) {
    preflightError = `Review input is ${untrustedChars} characters; the limit for automatic grading is ${MAX_UNTRUSTED_CHARS}.`;
  }

  writeFileSync(join(out, "meta.json"), JSON.stringify({ prNumber, headSha, targets, preflightError }, null, 2));
  await setStatus(headSha, "pending", preflightError ? "Preflight failed" : `Grading ${targets.length} recipe(s)`);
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

  if (failure) {
    console.error(`Cookbook review failed: ${failure}`);
    await upsertComment(prNumber, renderFailure(failure, ctx));
    await setStatus(headSha, "error", "Automatic grading failed; no score produced");
    process.exitCode = 1;
    return;
  }
  await upsertComment(prNumber, renderComment(review, targets, ctx));
  const status = statusFor(review);
  await setStatus(headSha, status.state, status.description);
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
