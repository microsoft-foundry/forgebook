import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { copilotArguments, parseArgs, runCopilot, runReview } from "./cli.mjs";
import { AXES, SCHEMA } from "./lib.mjs";

const repository = "microsoft-foundry/forgebook";
const head = "a".repeat(40);
const base = "b".repeat(40);

function response(notebook) {
  return JSON.stringify({
    schema: SCHEMA,
    recipes: [{
      notebook,
      hypothesis: "A tutorial.",
      success_criterion: "Complete the example.",
      confidence: "medium",
      confidence_reason: "Static review only.",
      verdict: "Not ready",
      verdict_reason: "More work is needed.",
      total: 0,
      scores: AXES.map(([axis, max]) => ({ axis, max, score: 0, notes: "Evidence." })),
      required_fixes: [],
      advisory: [],
      praise: "Clear scope.",
    }],
  });
}

function fixture({ notebook = "notebooks/demo.ipynb", changedHead = false } = {}) {
  const calls = [];
  let prReads = 0;
  const prPath = `/repos/${repository}/pulls/123`;
  const api = async (path, options = {}) => {
    calls.push({ path, options });
    assert.ok(!options.method || options.method === "GET", "only read requests are permitted");
    if (path === "/user") return { login: "reviewer" };
    if (path === prPath) {
      prReads += 1;
      return {
        state: "open",
        title: "Recipe",
        body: "Description",
        base: { ref: "main" },
        head: { sha: changedHead && prReads > 1 ? base : head },
      };
    }
    if (path === `${prPath}/files?per_page=100&page=1`) {
      return [{ filename: notebook, status: "added", additions: 1, deletions: 0 }];
    }
    if (path === `/repos/${repository}/compare/main...${head}?per_page=1`) {
      return { merge_base_commit: { sha: base } };
    }
    if (path === `/repos/${repository}/contents/registry.yaml?ref=${base}`) return Buffer.from("[]\n");
    if (path === `/repos/${repository}/contents/registry.yaml?ref=${head}`) {
      return Buffer.from(`- slug: demo\n  path: ${notebook}\n  title: Demo\n`);
    }
    const encoded = notebook.split("/").map(encodeURIComponent).join("/");
    if (path === `/repos/${repository}/contents/${encoded}?ref=${head}`) {
      return Buffer.from(JSON.stringify({ cells: [{ cell_type: "markdown", source: ["Example"] }] }));
    }
    throw new Error(`Unexpected API request: ${path}`);
  };
  return { api, calls, notebook };
}

test("argument parsing rejects invalid PRs and duplicate or incomplete options", () => {
  assert.equal(parseArgs(["123", "--repo", repository]).prNumber, 123);
  for (const args of [[], ["0"], ["1.5"], ["123", "--output"], ["123", "--repo", "a/b", "--repo", "c/d"]]) {
    assert.throws(() => parseArgs(args), /Usage/);
  }
});

test("Copilot invocation keeps the model read-only and uses the existing credit cap", () => {
  const args = copilotArguments();
  for (const flag of [
    "--available-tools=view,glob", "--allow-tool=read", "--deny-tool=shell", "--deny-tool=write",
    "--deny-tool=url", "--disable-builtin-mcps", "--no-custom-instructions", "--disallow-temp-dir",
    "--max-ai-credits=100",
  ]) assert.ok(args.includes(flag), flag);
  let invocation;
  const output = runCopilot("bundle", (command, commandArgs, options) => {
    invocation = { command, commandArgs, options };
    return { status: 0, stdout: "model response", stderr: "" };
  });
  assert.equal(output, "model response");
  assert.equal(invocation.options.cwd, "bundle");
  assert.equal(invocation.options.env.COPILOT_ALLOW_ALL, "false");
  assert.equal(invocation.options.env.COPILOT_PLUGIN_DIR_ONLY, "true");
  assert.throws(() => runCopilot("bundle", () => ({ status: 1, stderr: "sign-in failed" })), /sign-in failed/);
});

test("the Windows command invokes a local Copilot shim with intact arguments", { skip: process.platform !== "win32" }, () => {
  const root = mkdtempSync(join(tmpdir(), "forgebook-local-test-"));
  const bin = join(root, "fake bin");
  const bundle = join(root, "bundle path");
  mkdirSync(bin);
  mkdirSync(bundle);
  writeFileSync(join(bin, "copilot.cmd"), "@echo off\r\nnode \"%~dp0capture.cjs\" %*\r\n");
  writeFileSync(join(bin, "capture.cjs"), "process.stdout.write(JSON.stringify(process.argv.slice(2)));\n");
  const previousPath = process.env.PATH;
  try {
    process.env.PATH = `${bin};${previousPath ?? ""}`;
    assert.deepEqual(JSON.parse(runCopilot(bundle)), copilotArguments());
  } finally {
    if (previousPath === undefined) delete process.env.PATH;
    else process.env.PATH = previousPath;
    rmSync(root, { recursive: true, force: true });
  }
});

test("local review writes a report and makes no PR writes", async () => {
  const root = mkdtempSync(join(tmpdir(), "forgebook-local-test-"));
  const output = join(root, "review.md");
  const { api, calls, notebook } = fixture();
  let bundlePath;
  try {
    await runReview({ prNumber: 123, repository, output }, {
      api,
      grade: (bundle) => {
        bundlePath = bundle;
        assert.equal(existsSync(join(bundle, "..", "stage")), false, "raw notebooks are removed before grading");
        const files = readdirSync(join(bundle, "untrusted"));
        assert.ok(files.some((name) => /^[a-f0-9]{64}\.md$/.test(name)));
        assert.ok(files.every((name) => !name.endsWith(".ipynb")));
        assert.match(readFileSync(join(bundle, "untrusted", "MANIFEST.md"), "utf8"), /notebooks\/demo\.ipynb/);
        assert.equal(JSON.parse(readFileSync(join(bundle, "untrusted", "health.json"), "utf8"))[notebook].notebook, notebook);
        return response(notebook);
      },
      log: () => {},
    });
    const report = readFileSync(output, "utf8");
    assert.match(report, /Verdict: Not ready, 0\/105/);
    assert.match(report, new RegExp(`Assessed head: \`${head}\``));
    assert.doesNotMatch(report, /workflow run|Actions tab/);
    assert.ok(calls.every(({ path }) => !/\/statuses\/|\/comments/.test(path)));
    assert.equal(existsSync(bundlePath), false, "temporary review data is removed");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a PR path cannot become a local bundle path", async () => {
  const root = mkdtempSync(join(tmpdir(), "forgebook-local-test-"));
  const output = join(root, "review.md");
  const { api, notebook } = fixture({ notebook: "notebooks/..\\outside.ipynb" });
  try {
    await runReview({ prNumber: 123, repository, output }, {
      api,
      grade: (bundle) => {
        assert.ok(readdirSync(join(bundle, "untrusted")).some((name) => /^[a-f0-9]{64}\.md$/.test(name)));
        return response(notebook);
      },
      log: () => {},
    });
    assert.ok(existsSync(output));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("invalid responses and changed PR heads produce no report", async () => {
  const root = mkdtempSync(join(tmpdir(), "forgebook-local-test-"));
  try {
    const invalidOutput = join(root, "invalid.md");
    const invalid = fixture();
    await assert.rejects(
      runReview({ prNumber: 123, repository, output: invalidOutput }, { api: invalid.api, grade: () => "not JSON", log: () => {} }),
      /parseable JSON/,
    );
    assert.equal(existsSync(invalidOutput), false);

    const staleOutput = join(root, "stale.md");
    const stale = fixture({ changedHead: true });
    await assert.rejects(
      runReview({ prNumber: 123, repository, output: staleOutput }, { api: stale.api, grade: () => response(stale.notebook), log: () => {} }),
      /head changed/,
    );
    assert.equal(existsSync(staleOutput), false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("an existing report is not overwritten or charged for", async () => {
  const root = mkdtempSync(join(tmpdir(), "forgebook-local-test-"));
  const output = join(root, "review.md");
  writeFileSync(output, "keep");
  try {
    await assert.rejects(
      runReview({ prNumber: 123, repository, output }, {
        api: () => assert.fail("must not call GitHub"),
        grade: () => assert.fail("must not call Copilot"),
      }),
      /already exists/,
    );
    assert.equal(readFileSync(output, "utf8"), "keep");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
