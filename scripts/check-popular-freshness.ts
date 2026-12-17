import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { assertPopularDataFresh } from "./popular-freshness.js";

const popularPath = resolve(
  import.meta.dirname ?? ".",
  "../site/src/data/popular.json"
);
const data: unknown = JSON.parse(readFileSync(popularPath, "utf-8"));
const updatedAt =
  typeof data === "object" && data !== null && "updatedAt" in data
    ? data.updatedAt
    : undefined;

assertPopularDataFresh(updatedAt);
console.log(`[popular-freshness] popular.json is fresh (updatedAt: ${updatedAt}).`);
