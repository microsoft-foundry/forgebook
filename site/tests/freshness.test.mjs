import assert from "node:assert/strict";
import { test } from "node:test";
import { cardName, freshnessStatus, initials } from "../src/lib/freshness.ts";

const now = Date.parse("2026-12-11T06:00:00Z");

test("freshness lasts 30 days from publication or revision, and New wins", () => {
  assert.equal(freshnessStatus({ date: "2026-12-11" }, now), "new");
  assert.equal(freshnessStatus({ date: "2026-11-12" }, now), "new");
  assert.equal(freshnessStatus({ date: "2026-11-11" }, now), null);
  assert.equal(freshnessStatus({ date: "2026-06-02", updated: "2026-11-24" }, now), "updated");
  assert.equal(freshnessStatus({ date: "2026-06-02", updated: "2026-11-11" }, now), null);
  assert.equal(freshnessStatus({ date: "2026-12-02", updated: "2026-12-08" }, now), "new");
  assert.equal(freshnessStatus({}, now), null);
});

test("card names say the status once and give every date its verb", () => {
  const name = (recipe, names = []) => {
    const parts = cardName({ title: "Recipe", ...recipe }, freshnessStatus(recipe, now), names);
    return parts.base + parts.by;
  };
  assert.equal(name({ date: "2026-12-02" }, ["Nick Brady"]), "Recipe, new, published 2026-12-02. By Nick Brady.");
  assert.equal(name({ date: "2026-12-02", updated: "2026-12-08" }), "Recipe, new, revised 2026-12-08.");
  assert.equal(name({ date: "2026-06-02", updated: "2026-11-24" }, ["Ann", "Bo", "Cy"]), "Recipe, updated 2026-11-24. By Ann, Bo, and Cy.");
  assert.equal(name({ date: "2026-06-02" }), "Recipe, published 2026-06-02.");
  assert.equal(name({}), "Recipe.");
});

test("initials fall back for handles and empty names", () => {
  assert.equal(initials("Arun Kumar Thiagarajan"), "AT");
  assert.equal(initials("new-contributor"), "NC");
  assert.equal(initials("farzad528"), "F");
  assert.equal(initials(""), "?");
});
