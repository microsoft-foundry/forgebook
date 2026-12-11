import { expect, test } from "@playwright/test";
import { sitePath } from "./site-path";

const FEED = sitePath("/rss.xml");

function decodeXml(value: string): string {
  return value
    .replaceAll("&amp;", "&")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&apos;", "'");
}

test("RSS links carry attribution while item GUIDs stay stable", async ({ request }) => {
  const response = await request.get(FEED);
  expect(response.ok()).toBe(true);

  const xml = await response.text();
  const items = [...xml.matchAll(/<item>([\s\S]*?)<\/item>/g)].map(([, item]) => item);
  expect(items.length).toBeGreaterThan(0);

  const guids = items.map((item) => {
    const link = item.match(/<link>([^<]+)<\/link>/)?.[1];
    const guid = item.match(/<guid isPermaLink="false">([^<]+)<\/guid>/)?.[1];
    expect(link).toBeTruthy();
    expect(guid).toBeTruthy();

    const trackedLink = new URL(decodeXml(link!));
    const stableGuid = decodeXml(guid!);
    expect(trackedLink.searchParams.get("utm_source")).toBe("forgebook-rss");
    expect(trackedLink.searchParams.get("utm_medium")).toBe("feed");
    trackedLink.searchParams.delete("utm_source");
    trackedLink.searchParams.delete("utm_medium");
    expect(stableGuid).toBe(trackedLink.href);
    return stableGuid;
  });

  expect(new Set(guids).size).toBe(items.length);
});
