import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { parse } from "yaml";

const workflow = parse(readFileSync(new URL("../../.github/workflows/cookbook-review.yml", import.meta.url), "utf8"));
const { prepare, grade, publish } = workflow.jobs;
const allSteps = Object.values(workflow.jobs).flatMap((job) => job.steps);

test("workflow defaults to no permissions and scopes each job", () => {
  assert.deepEqual(workflow.permissions, {});
  assert.deepEqual(prepare.permissions, { contents: "read", "pull-requests": "read", statuses: "write" });
  assert.deepEqual(grade.permissions, { "copilot-requests": "write" });
  assert.deepEqual(publish.permissions, { contents: "read", "pull-requests": "write", statuses: "write" });
});

test("PR code is never checked out", () => {
  for (const step of allSteps.filter((s) => String(s.uses).startsWith("actions/checkout@"))) {
    assert.equal(step.with.ref, "${{ github.event.repository.default_branch }}");
    assert.equal(step.with["persist-credentials"], false);
  }
  assert.equal(grade.steps.some((s) => String(s.uses).startsWith("actions/checkout@")), false);
});

test("third-party actions are pinned to full commit SHAs", () => {
  for (const step of allSteps.filter((s) => s.uses)) assert.match(step.uses, /@[a-f0-9]{40}$/, step.uses);
});

test("Copilot CLI is pinned and confined to read-only tools", () => {
  assert.match(workflow.env.COPILOT_CLI_VERSION, /^\d+\.\d+\.\d+(-\d+)?$/);
  const run = grade.steps.find((s) => s.name === "Grade with the cookbook-review rubric").run;
  for (const flag of ["--available-tools=view,glob", "--deny-tool=shell", "--deny-tool=write", "--deny-tool=url", "--disable-builtin-mcps", "--no-custom-instructions", "--max-ai-credits="]) {
    assert.ok(run.includes(flag), flag);
  }
  assert.doesNotMatch(run, /--allow-all|--yolo|--model/);
});

test("manual reruns only run the default-branch workflow", () => {
  assert.equal(workflow.on.workflow_dispatch.inputs.pr_number.required, true);
  assert.match(prepare.if, /github\.ref == 'refs\/heads\/main'/);
});

test("crashes in prepare or publish still leave an explicit error status", () => {
  const collectFallback = prepare.steps.find((s) => s.name === "Mark the commit when collection crashes");
  assert.match(collectFallback.if, /failure\(\)/);
  const publishFallback = publish.steps.find((s) => s.name === "Mark the commit when publishing crashes");
  assert.match(publishFallback.if, /failure\(\) && steps\.publish\.outputs\.reported != 'true'/);
  for (const step of [collectFallback, publishFallback]) {
    assert.match(step.run, /state=error/);
    assert.doesNotMatch(step.run, /\$\{\{/);
  }
});
