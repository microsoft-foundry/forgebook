import { expect, test } from "@playwright/test";
import { publicSiteUrl, sitePath } from "./site-path";

const HOME = sitePath("/");
const NOTEBOOK = sitePath("/notebook/foundry-agent-part-1/");

async function readJsonLd(page: import("@playwright/test").Page) {
  const raw = await page.locator('script[type="application/ld+json"]').first().textContent();
  expect(raw).toBeTruthy();
  return JSON.parse(raw!);
}

test.describe("SEO metadata", () => {
  test("homepage exposes discovery metadata and WebSite JSON-LD", async ({ page }) => {
    await page.goto(HOME);

    await expect(page).toHaveTitle("Forgebook | Microsoft Foundry notebook recipes");
    await expect(page.locator('meta[name="description"]')).toHaveAttribute(
      "content",
      /Microsoft Foundry cookbook of runnable Jupyter notebook recipes/,
    );
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
      "href",
      publicSiteUrl("/"),
    );
    await expect(page.locator('meta[property="og:type"]')).toHaveAttribute("content", "website");
    await expect(page.locator('link[rel="alternate"][type="application/rss+xml"]')).toHaveAttribute(
      "href",
      publicSiteUrl("/rss.xml"),
    );

    const jsonLd = await readJsonLd(page);
    expect(jsonLd["@context"]).toBe("https://schema.org");
    expect(jsonLd["@graph"].some((node: { "@type": string }) => node["@type"] === "WebSite")).toBe(true);
    expect(jsonLd["@graph"].some((node: { "@type": string }) => node["@type"] === "Organization")).toBe(true);
  });

  test("recipe pages expose article metadata and TechArticle JSON-LD", async ({ page }) => {
    await page.goto(NOTEBOOK);

    await expect(page.getByRole("heading", { name: "Create Your First Agent (Part 1)", level: 1 })).toBeVisible();
    await expect(page.locator('link[rel="canonical"]')).toHaveAttribute(
      "href",
      publicSiteUrl("/notebook/foundry-agent-part-1/"),
    );
    await expect(page.locator('meta[property="og:type"]')).toHaveAttribute("content", "article");
    await expect(page.locator('meta[property="article:published_time"]')).toHaveAttribute(
      "content",
      "2026-06-02T00:00:00.000Z",
    );

    const jsonLd = await readJsonLd(page);
    const article = jsonLd["@graph"].find((node: { "@type": string }) => node["@type"] === "TechArticle");
    expect(article).toMatchObject({
      headline: "Create Your First Agent (Part 1)",
      learningResourceType: "Jupyter notebook recipe",
      programmingLanguage: "Python",
      isBasedOn: "https://github.com/microsoft-foundry/forgebook/blob/main/notebooks/foundry-agent-part-1.ipynb",
    });
    expect(article.author[0].name).toBeTruthy();
  });

  test("robots.txt and llms.txt expose crawl and AI discovery hints", async ({ page }) => {
    const robots = await page.request.get(sitePath("/robots.txt"));
    expect(robots.ok()).toBe(true);
    expect(await robots.text()).toContain(
      "Sitemap: https://microsoft-foundry.github.io/forgebook/sitemap-index.xml",
    );

    const llms = await page.request.get(sitePath("/llms.txt"));
    expect(llms.ok()).toBe(true);
    const llmsText = await llms.text();
    expect(llmsText).toContain("## Recipes");
    expect(llmsText).toContain(
      "[Create Your First Agent (Part 1)](https://microsoft-foundry.github.io/forgebook/notebook/foundry-agent-part-1.md)",
    );
    expect(llmsText).toContain("## Optional");
    expect(llmsText).not.toContain("Raw Markdown page:");
    expect(llmsText).not.toContain("Source notebook:");
  });

  test("sitemap includes homepage and recipe URLs", async ({ page }) => {
    const sitemap = await page.request.get(sitePath("/sitemap-index.xml"));
    expect(sitemap.ok()).toBe(true);

    const sitemapIndex = await sitemap.text();
    const sitemapUrl = sitemapIndex.match(/<loc>([^<]+sitemap-[^<]+\.xml)<\/loc>/)?.[1];
    expect(sitemapUrl).toBeTruthy();

    const urls = await page.request.get(new URL(sitemapUrl!, page.url()).pathname);
    expect(urls.ok()).toBe(true);
    const body = await urls.text();
    expect(body).toContain(publicSiteUrl("/"));
    expect(body).toContain(publicSiteUrl("/notebook/foundry-agent-part-1/"));
    expect(body).not.toContain("foundry-agent-part-1.md");
    expect(body).not.toContain("raw.md");
  });

  test("RSS feed exposes valid creator and current build metadata", async ({ page }) => {
    const response = await page.request.get(sitePath("/rss.xml"));
    expect(response.ok()).toBe(true);

    const xml = await response.text();
    const feed = await page.evaluate((source) => {
      const document = new DOMParser().parseFromString(source, "application/xml");
      const items = Array.from(document.getElementsByTagName("item"));
      const lastBuildDate = document.getElementsByTagName("lastBuildDate")[0]?.textContent || "";
      const creators = document.getElementsByTagNameNS(
        "http://purl.org/dc/elements/1.1/",
        "creator",
      );

      return {
        hasParseError: document.getElementsByTagName("parsererror").length > 0,
        version: document.documentElement.getAttribute("version"),
        hasDublinCoreNamespace:
          document.documentElement.getAttribute("xmlns:dc") ===
          "http://purl.org/dc/elements/1.1/",
        creatorCount: creators.length,
        firstCreator: creators[0]?.textContent || "",
        authorElementCount: document.getElementsByTagName("author").length,
        itemCount: items.length,
        lastBuildTime: Date.parse(lastBuildDate),
      };
    }, xml);

    expect(feed.hasParseError).toBe(false);
    expect(feed.version).toBe("2.0");
    expect(feed.hasDublinCoreNamespace).toBe(true);
    expect(feed.creatorCount).toBeGreaterThan(0);
    expect(feed.firstCreator).toBeTruthy();
    expect(feed.authorElementCount).toBe(0);
    expect(Number.isFinite(feed.lastBuildTime)).toBe(true);
    expect(feed.lastBuildTime).toBeLessThanOrEqual(Date.now() + 60 * 1000);
    expect(feed.itemCount).toBeGreaterThan(0);
  });
});
