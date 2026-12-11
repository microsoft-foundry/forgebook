import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { recordSnapshot } from "../src/lib/publication.ts";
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

test("featured images must exist inside local media and describe the selected artwork", () => {
  const root = fileURLToPath(new URL("../../", import.meta.url));
  const path = "media/foundry-agent-part-1/01-project-endpoint.png";
  assert.doesNotThrow(() => validateFeaturedImage(root, { path, alt: "Project endpoint in the portal" }));
  for (const value of [{ path, alt: " " }, { path: "media/../authors.yaml", alt: "a" },
    { path: "https://example.com/test.png", alt: "b" }, { path: "media/missing.png", alt: "c" }]) {
    assert.throws(() => validateFeaturedImage(root, value), /featuredImage/);
  }
});
