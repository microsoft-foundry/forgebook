import assert from "node:assert/strict";
import test from "node:test";
import { buildPopularQuery } from "./popular-query.js";

const options = {
  publishedSlugs: ["recipe-one", "recipe-two"],
  since: "2026-06-02T00:00:00Z",
  days: 30,
  limit: 6,
  host: "microsoft-foundry.github.io",
  basePath: "/forgebook",
};

test("Popular query excludes SDK-tagged synthetic and known crawler traffic", () => {
  const query = buildPopularQuery(options);
  assert.match(query, /\| where isempty\(operation_SyntheticSource\)/);
  assert.match(query, /\| where not\(client_Browser matches regex @".*bot\|crawler\|spider\|headless\|indexer.*"\)/);
  assert.match(query, /host == "microsoft-foundry\.github\.io"/);
  assert.match(query, /recipe-one/);
});

test("Popular query escapes a custom base path before constructing its route pattern", () => {
  const query = buildPopularQuery({ ...options, basePath: "/forgebook/preview.pr-1" });
  assert.match(query, /forgebook\/preview\\.pr-1\/notebook/);
});
