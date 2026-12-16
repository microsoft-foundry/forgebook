import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { recipePublication, recordSnapshot } from "../src/lib/publication.ts";
import { validateFeaturedImage } from "../src/lib/featured-image.mts";

test("first publication survives draft dates, routine edits, relisting, and explicit updates", () => {
  const history = new Map();
  const first = { slug: "original", date: "2026-02-01" };
  const later = { slug: "new-recipe", date: "2026-06-05" };
  recordSnapshot(history, [first], "2026-05-28");
  recordSnapshot(history, [first, later], "2026-10-03");
  recordSnapshot(history, [{ ...first, revision: 2 }, later], "2026-11-17");
  recordSnapshot(history, [later], "2026-11-25");
  recordSnapshot(history, [{ ...first, revision: 2 }, later], "2026-12-01");
  assert.deepEqual(history.get(first.slug), { date: "2026-06-02", updated: "2026-11-17", revision: 2 });
  assert.deepEqual(history.get(later.slug), { date: "2026-10-03", revision: 1 });
});

test("only PR previews highlight new slugs and revision increases without changing dates", () => {
  const entry = { slug: "recipe" };
  const published = { date: "2026-06-02", updated: "2026-10-03", revision: 2 };
  const revision = { ...entry, revision: 3 };
  assert.deepEqual(recipePublication(entry, undefined, true), { date: undefined, updated: undefined, inPr: true });
  assert.deepEqual(recipePublication(revision, published, true), {
    date: published.date, updated: published.updated, inPr: true,
  });
  assert.equal(recipePublication({ ...entry, revision: 2 }, published, true).inPr, false);
  assert.equal(recipePublication(revision, published, false).inPr, false);
  assert.equal(recipePublication(entry, undefined, false).inPr, false);
  assert.throws(() => recipePublication(entry, published, true), /decrease a published revision/);
});

test("featured images must exist inside local media and describe the selected artwork", () => {
  const root = fileURLToPath(new URL("../../", import.meta.url));
  const path = "media/foundry-agent-part-1/01-project-endpoint.png";
  assert.doesNotThrow(() => validateFeaturedImage(root, { path, alt: "Project endpoint in the portal" }));
  for (const value of [{ path, alt: " " }, { path: "media/../authors.yaml", alt: "a" },
    { path: "https://example.com/test.png", alt: "b" }, { path: "media/missing.png", alt: "c" }]) {
    assert.throws(() => validateFeaturedImage(root, value), /featuredImage/);
  }
});
