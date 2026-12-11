/**
 * Persist privacy-preserving monthly traffic aggregates beyond App Insights'
 * 90-day retention window. Never stores raw referrers, queries, IPs, or UAs.
 */
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { DefaultAzureCredential } from "@azure/identity";
import { LogsQueryClient } from "@azure/monitor-query-logs";

export interface TrafficHistoryRow {
  month: string;
  source: string;
  classification: "human" | "ai-referral" | "crawler" | "synthetic";
  page: string;
  views: number;
  sessions: number;
}

export interface TrafficHistory {
  schemaVersion: 1;
  updatedAt: string;
  months: Record<string, TrafficHistoryRow[]>;
}

interface QueryRow {
  month: string;
  source: string;
  classification: TrafficHistoryRow["classification"];
  page: string;
  views: number;
  sessions: number;
}

const RESOURCE_ID = process.env.APP_INSIGHTS_RESOURCE_ID;
const HOST = (process.env.POPULAR_HOST || "microsoft-foundry.github.io").toLowerCase();
const BASE_PATH = (process.env.POPULAR_BASE_PATH || "/forgebook").replace(/\/+$/, "");
const OUTPUT_PATH = resolve(import.meta.dirname ?? ".", "../analytics/traffic-history.json");
const RETENTION_DAYS = 90;

// Every value referralSource() below can return.
const TRAFFIC_SOURCES = new Set([
  "ai-assistant", "search", "microsoft-docs", "m365", "github", "social", "internal", "direct", "other",
]);

const sourceClassification = `
let referralSource = (ref:string, url:string) {
  let host = tolower(tostring(parse_url(ref).Host));
  let utm = tolower(tostring(parse_url(url)["Query Parameters"]["utm_source"]));
  case(
    utm has_any ("chatgpt", "openai", "perplexity", "copilot", "claude", "gemini") or
      host has_any ("chatgpt.com", "chat.openai.com", "perplexity.ai", "copilot.microsoft.com", "claude.ai", "gemini.google.com", "you.com", "phind.com", "chat.deepseek.com", "grok.com", "meta.ai"), "ai-assistant",
    host matches regex @"(^|\\.)google\\.[a-z.]+$" or
      host has_any ("bing.com", "duckduckgo.com", "search.yahoo.com", "yandex.", "baidu.com", "ecosia.org", "search.brave.com", "startpage.com", "naver.com"), "search",
    host has_any ("learn.microsoft.com", "techcommunity.microsoft.com", "devblogs.microsoft.com", "ai.azure.com", "azure.microsoft.com"), "microsoft-docs",
    host has_any ("teams.", "outlook.", "office.com", "sharepoint.com", "onecdn.static.microsoft", "loop.cloud.microsoft", "engage.cloud.microsoft", "yammer"), "m365",
    host has_any ("github.com", "github.io") and host !has "microsoft-foundry.github.io", "github",
    host has_any ("linkedin.com", "lnkd.in", "t.co", "x.com", "twitter.com", "reddit.com", "news.ycombinator.com", "youtube.com", "bsky.app", "facebook.com"), "social",
    host == "${HOST}", "internal",
    isempty(host), "direct",
    "other")
};
`;

export const trafficHistoryQuery = `
${sourceClassification}
pageViews
| where timestamp >= ago(${RETENTION_DAYS}d)
| where tolower(tostring(parse_url(tostring(url)).Host)) == "${HOST}"
| extend page = tostring(parse_url(tostring(url)).Path)
| where page == "${BASE_PATH}" or page startswith "${BASE_PATH}/"
| extend source = referralSource(tostring(customDimensions.refUri), tostring(url))
| extend browser = tolower(tostring(client_Browser))
| extend classification = case(
    isnotempty(operation_SyntheticSource), "synthetic",
    browser matches regex @"(bot|crawler|spider|headless|indexer)", "crawler",
    source == "ai-assistant", "ai-referral",
    "human")
| summarize pageViewCount = count(), sessionCount = dcount(session_Id) by month = format_datetime(startofmonth(timestamp), "yyyy-MM"), source, classification, page
| order by month asc, source asc, classification asc, page asc
`;

function validRow(row: QueryRow): TrafficHistoryRow {
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(row.month)) {
    throw new Error(`Invalid traffic-history month: ${row.month}`);
  }
  if (!TRAFFIC_SOURCES.has(row.source)) {
    throw new Error(`Invalid traffic-history source: ${row.source}`);
  }
  if (!["human", "ai-referral", "crawler", "synthetic"].includes(row.classification)) {
    throw new Error(`Invalid traffic-history classification: ${row.classification}`);
  }
  if (!row.page.startsWith("/") || row.page.includes("?")) {
    throw new Error(`Invalid traffic-history page path: ${row.page}`);
  }
  if (!Number.isSafeInteger(row.views) || row.views < 0 ||
      !Number.isSafeInteger(row.sessions) || row.sessions < 0) {
    throw new Error(`Invalid traffic-history counts for ${row.month}/${row.page}`);
  }
  return row;
}

// The 90-day window usually starts partway through a month, so the oldest month it returns is incomplete. Only months
// that begin inside the window are refreshed; earlier months keep their archived totals.
function startsInWindow(month: string, windowStart: Date): boolean {
  return Date.parse(`${month}-01T00:00:00.000Z`) >= windowStart.getTime();
}

export function mergeTrafficHistory(
  existing: TrafficHistory | null,
  incomingRows: QueryRow[],
  updatedAt: string,
  windowStart: Date,
): TrafficHistory {
  const rows = incomingRows.map(validRow).filter(({ month }) => startsInWindow(month, windowStart));
  const refreshedMonths = new Set(rows.map(({ month }) => month));
  const months = { ...(existing?.months ?? {}) };

  for (const month of refreshedMonths) {
    months[month] = rows
      .filter((row) => row.month === month)
      .sort((a, b) =>
        a.source.localeCompare(b.source) ||
        a.classification.localeCompare(b.classification) ||
        a.page.localeCompare(b.page)
      );
  }

  return {
    schemaVersion: 1,
    updatedAt,
    months: Object.fromEntries(
      Object.entries(months).sort(([a], [b]) => a.localeCompare(b)),
    ),
  };
}

function readExistingHistory(): TrafficHistory | null {
  if (!existsSync(OUTPUT_PATH)) return null;
  const parsed = JSON.parse(readFileSync(OUTPUT_PATH, "utf8")) as TrafficHistory;
  if (parsed.schemaVersion !== 1 || !parsed.months || typeof parsed.months !== "object") {
    throw new Error(`Unsupported traffic history format in ${OUTPUT_PATH}`);
  }
  return parsed;
}

async function main(): Promise<void> {
  if (!RESOURCE_ID) throw new Error("APP_INSIGHTS_RESOURCE_ID is required");

  const client = new LogsQueryClient(new DefaultAzureCredential());
  const result = await client.queryResource(RESOURCE_ID, trafficHistoryQuery, {
    duration: `P${RETENTION_DAYS}D`,
  });
  if (result.status !== "Success") {
    throw new Error(`App Insights query failed: ${JSON.stringify(result.error)}`);
  }
  // Taken after the query returns, so it is never earlier than the server's ago(90d).
  const windowStart = new Date(Date.now() - RETENTION_DAYS * 86_400_000);

  const rows = (result.tables[0]?.rows ?? []).map((row): QueryRow => ({
    month: String(row[0]),
    source: String(row[1]),
    classification: String(row[2]) as QueryRow["classification"],
    page: String(row[3]),
    views: Number(row[4]),
    sessions: Number(row[5]),
  }));
  const history = mergeTrafficHistory(
    readExistingHistory(),
    rows,
    new Date().toISOString(),
    windowStart,
  );
  mkdirSync(dirname(OUTPUT_PATH), { recursive: true });
  const temporaryPath = `${OUTPUT_PATH}.tmp`;
  writeFileSync(temporaryPath, `${JSON.stringify(history, null, 2)}\n`, "utf8");
  renameSync(temporaryPath, OUTPUT_PATH);
  const refreshed = new Set(rows.filter(({ month }) => startsInWindow(month, windowStart)).map(({ month }) => month));
  console.log(
    `[traffic-history] Refreshed ${refreshed.size} month(s), ` +
    `preserving ${Object.keys(history.months).length} months in ${OUTPUT_PATH}.`,
  );
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch((error: unknown) => {
    console.error(error);
    process.exitCode = 1;
  });
}
