import assert from "node:assert/strict";
import test from "node:test";
import { assertPopularDataFresh } from "./popular-freshness.js";

const now = Date.parse("2026-12-16T12:00:00.000Z");

test("popular data at the 48-hour limit is fresh", () => {
  assert.doesNotThrow(() =>
    assertPopularDataFresh("2026-12-14T12:00:00.000Z", now)
  );
});

test("popular data older than 48 hours blocks deployment", () => {
  assert.throws(
    () => assertPopularDataFresh("2026-12-14T11:59:59.999Z", now),
    /maximum permitted age is 48 hours/
  );
});

test("missing, invalid, or future timestamps are rejected", () => {
  for (const updatedAt of [undefined, "not-a-date", "2026-12-16T12:00:01.000Z"]) {
    assert.throws(() => assertPopularDataFresh(updatedAt, now));
  }
});
