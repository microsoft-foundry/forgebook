import assert from "node:assert/strict";
import test from "node:test";
import { mergeTrafficHistory, trafficHistoryQuery, type TrafficHistory } from "./traffic-history.js";

const previous: TrafficHistory = {
  schemaVersion: 1,
  updatedAt: "2026-09-01T00:00:00.000Z",
  months: {
    "2026-07": [{
      month: "2026-07",
      source: "search",
      classification: "human",
      page: "/forgebook/",
      views: 10,
      sessions: 8,
    }],
    "2026-09": [{
      month: "2026-09",
      source: "direct",
      classification: "human",
      page: "/forgebook/",
      views: 3,
      sessions: 2,
    }],
  },
};

test("monthly query only summarizes production Forgebook page paths", () => {
  assert.match(trafficHistoryQuery, /parse_url\(tostring\(url\)\)\.Host/);
  assert.match(trafficHistoryQuery, /timestamp >= ago\(90d\)/);
  assert.match(trafficHistoryQuery, /operation_SyntheticSource/);
  assert.match(trafficHistoryQuery, /format_datetime\(startofmonth\(timestamp\), "yyyy-MM"\)/);
  assert.doesNotMatch(trafficHistoryQuery, /client_IP|customDimensions\.query|refUri\s*,/);
});

test("new results replace overlapping months and preserve months outside retention", () => {
  const incoming = [{
    month: "2026-09",
    source: "search",
    classification: "human" as const,
    page: "/forgebook/notebook/example/",
    views: 12,
    sessions: 9,
  }];
  const merged = mergeTrafficHistory(previous, incoming, "2026-12-11T00:00:00.000Z");
  assert.deepEqual(Object.keys(merged.months), ["2026-07", "2026-09"]);
  assert.deepEqual(merged.months["2026-09"], incoming);
  assert.equal(merged.months["2026-07"][0].views, 10);
  assert.equal(merged.updatedAt, "2026-12-11T00:00:00.000Z");
});

test("invalid months, paths, classifications, and counts are rejected", () => {
  const base = {
    month: "2026-12",
    source: "search",
    classification: "human" as const,
    page: "/forgebook/",
    views: 1,
    sessions: 1,
  };
  for (const invalid of [
    { ...base, month: "2026-13" },
    { ...base, page: "https://example.com/" },
    { ...base, classification: "reader" as "human" },
    { ...base, views: -1 },
  ]) {
    assert.throws(() => mergeTrafficHistory(null, [invalid], "2026-12-11T00:00:00.000Z"));
  }
});
