import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { parse } from "yaml";

const workflow = parse(readFileSync(new URL("../.github/workflows/deploy.yml", import.meta.url), "utf8"));
const preview = parse(readFileSync(new URL("../.github/workflows/preview.yml", import.meta.url), "utf8"));
const diagnostic = parse(readFileSync(new URL("../.github/workflows/validate-popular-fetch.yml", import.meta.url), "utf8"));
const job = workflow.jobs["build-and-deploy"];
const login = job.steps.find((step) => step.uses?.startsWith("azure/login@"));
const refresh = job.steps.find((step) => step.id === "refresh-popular");

test("Azure authentication is optional and only a successful login permits the query", () => {
  assert.ok(login);
  assert.equal(login.id, "azure-login");
  assert.equal(login["continue-on-error"], true);
  assert.ok(refresh);
  assert.equal(refresh.if, "steps.azure-login.outcome == 'success'");
  assert.equal(refresh["continue-on-error"], true);
  assert.equal(refresh.run, "npx tsx fetch-popular.ts");
  assert.ok(job.steps.indexOf(login) < job.steps.indexOf(refresh));
});

for (const [id, reason] of [["azure-login", "Azure login"], ["refresh-popular", "App Insights refresh"]]) {
  test(`${reason} failure emits a fallback warning before building`, () => {
    const warning = job.steps.find((step) => step.if === `steps.${id}.outcome == 'failure'`);
    assert.ok(warning, "Use outcome, not conclusion: continue-on-error changes conclusion to success");
    assert.match(warning.run, /::warning::/);
    assert.ok(warning.run.includes(reason));
    assert.match(warning.run, /committed site\/src\/data\/popular\.json fallback/);
    const build = job.steps.find((step) => step.run === "npm run build");
    assert.ok(build);
    assert.ok(job.steps.indexOf(refresh) < job.steps.indexOf(warning));
    assert.ok(job.steps.indexOf(warning) < job.steps.indexOf(build));
    if (id === "azure-login") {
      assert.match(warning.run, /skipping the optional App Insights refresh/);
      assert.match(warning.run, /remain stale/);
    }
  });
}

test("only login and refresh may fail without blocking the normal Pages pipeline", () => {
  assert.equal(job.if, undefined);
  assert.equal(job["continue-on-error"] ?? false, false);
  assert.deepEqual(job.steps.filter((step) => step["continue-on-error"]).map((step) => step.id), [
    "azure-login",
    "refresh-popular",
  ]);
  const buildIndex = job.steps.findIndex((step) => step.run === "npm run build");
  assert.ok(buildIndex >= 0);
  const pipeline = job.steps.slice(buildIndex);
  assert.ok(pipeline.some((step) => step.run === "npm run test:a11y"));
  assert.ok(pipeline.some((step) => step.uses?.startsWith("JamesIves/github-pages-deploy-action@")));
  for (const step of pipeline) {
    assert.equal(step.if, undefined, "Build, checks, and deployment must retain their default success() gate");
  }
});

test("the manual authentication diagnostic remains strict", () => {
  const validate = diagnostic.jobs.validate;
  assert.equal(validate["continue-on-error"] ?? false, false);
  for (const step of validate.steps) {
    assert.equal(step["continue-on-error"] ?? false, false);
  }
});

test("PR preview runs the deployment fallback regression checks", () => {
  const check = preview.jobs["build-and-preview"].steps.find((step) => step.run === "npm run test:deploy-workflow");
  assert.ok(check);
  assert.equal(check["working-directory"], "./scripts");
});
