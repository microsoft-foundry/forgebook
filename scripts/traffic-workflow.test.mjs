import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { parse } from "yaml";

const workflow = parse(
  readFileSync(new URL("../.github/workflows/monthly-traffic-history.yml", import.meta.url), "utf8"),
);

test("monthly traffic history runs on a schedule and can be dispatched manually", () => {
  assert.deepEqual(workflow.on.schedule, [{ cron: "0 8 1 * *" }]);
  assert.ok(Object.hasOwn(workflow.on, "workflow_dispatch"));
});

test("monthly traffic workflow can create its review pull request", () => {
  assert.equal(workflow.permissions.contents, "write");
  assert.equal(workflow.permissions["pull-requests"], "write");
});

test("monthly traffic updates are proposed as a PR rather than pushed to main", () => {
  const steps = workflow.jobs.refresh.steps;
  assert.ok(steps.some((step) => step.uses?.startsWith("azure/login@")));
  const proposal = steps.find((step) => step.uses?.startsWith("peter-evans/create-pull-request@"));
  assert.ok(proposal);
  assert.equal(proposal.with.branch, "automation/monthly-traffic-history");
  assert.equal(proposal.with["add-paths"], "analytics/traffic-history.json");
  assert.ok(!steps.some((step) => step.run?.includes("git push")));
});
