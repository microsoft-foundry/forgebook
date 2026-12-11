import rss from "@astrojs/rss";
import { getCollection } from "astro:content";
import type { APIContext } from "astro";
import { REPO_URL, SITE, withBase, BASE_URL } from "@/config";
import { loadAuthorsCache } from "@/lib/registry";

export async function GET(context: APIContext) {
  const notebooks = await getCollection("notebooks");
  const authorsCache = loadAuthorsCache();
  const siteUrl = context.site!;
  // Include base path in site URL for correct channel link
  const siteWithBase = new URL(BASE_URL, siteUrl).href;
  const feedUrl = new URL(withBase("/rss.xml"), siteUrl).href;

  // Sort by date descending (undated entries last)
  const sorted = [...notebooks].sort((a, b) => {
    const da = a.data.date ? new Date(a.data.date).getTime() : 0;
    const db = b.data.date ? new Date(b.data.date).getTime() : 0;
    return db - da;
  });

  const lastBuildDate = new Date().toUTCString();
  const escapeXmlText = (value: string) =>
    value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");

  return rss({
    title: SITE.name,
    description: SITE.description,
    site: siteWithBase,
    xmlns: {
      atom: "http://www.w3.org/2005/Atom",
      dc: "http://purl.org/dc/elements/1.1/",
    },
    items: sorted.map((notebook) => {
      // Resolve author display names from authors.yaml
      const authorNames = notebook.data.authors
        .map((a: { github: string }) => authorsCache[a.github]?.name ?? a.github)
        .join(", ");
      const stableLink = new URL(
        withBase(`/notebook/${notebook.data.slug}/`),
        siteUrl,
      ).href;
      const trackedLink = new URL(stableLink);
      trackedLink.searchParams.set("utm_source", "forgebook-rss");
      trackedLink.searchParams.set("utm_medium", "feed");

      return {
        title: notebook.data.title,
        // Only include pubDate when the entry has an explicit date
        ...(notebook.data.date
          ? { pubDate: new Date(notebook.data.date) }
          : {}),
        description: notebook.data.description || "",
        // Absolute URL for NLWeb compatibility (used as document identifier)
        link: trackedLink.href,
        categories: notebook.data.tags || [],
        customData: `<dc:creator>${escapeXmlText(authorNames)}</dc:creator><guid isPermaLink="false">${escapeXmlText(stableLink)}</guid>`,
      };
    }),
    customData: `<language>en-us</language>
<lastBuildDate>${lastBuildDate}</lastBuildDate>
<atom:link href="${feedUrl}" rel="self" type="application/rss+xml"/>
<docs>${REPO_URL}</docs>`,
    stylesheet: withBase("/rss/styles.xsl"),
  });
}
