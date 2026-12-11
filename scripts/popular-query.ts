export interface PopularQueryOptions {
  publishedSlugs: string[];
  since: string;
  days: number;
  limit: number;
  host: string;
  basePath: string;
}

function escapeKustoString(value: string): string {
  return value.replaceAll("\\", "\\\\").replaceAll('"', '\\"');
}

export function buildPopularQuery({
  publishedSlugs,
  since,
  days,
  limit,
  host,
  basePath,
}: PopularQueryOptions): string {
  const normalizedBasePath = basePath.replace(/\/+$/, "");
  const recipePathPattern = `^${normalizedBasePath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}/notebook/([^/]+)/?$`;

  return `
let publishedSlugs = dynamic(${JSON.stringify(publishedSlugs)});
pageViews
| where timestamp >= datetime(${since})
| where isempty(operation_SyntheticSource)
| where not(client_Browser matches regex @"(?i)(bot|crawler|spider|headless|indexer)")
| extend parsedUrl = parse_url(tostring(url))
| extend host = tolower(tostring(parsedUrl.Host)), path = tostring(parsedUrl.Path)
| where host == "${escapeKustoString(host.toLowerCase())}"
| extend slug = extract(@"${recipePathPattern}", 1, path)
| where isnotempty(slug) and slug in (publishedSlugs)
| summarize sinceLaunchViews = count(), recentViews = countif(timestamp > ago(${days}d)) by slug
| where recentViews > 0
| order by recentViews desc, sinceLaunchViews desc, slug asc
| take ${limit}
`;
}
