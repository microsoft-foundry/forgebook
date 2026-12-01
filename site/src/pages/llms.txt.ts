import type { APIRoute } from "astro";
import { getCollection } from "astro:content";
import { CANONICAL_SITE_URL, REPO_URL, SITE } from "@/config";

const singleLine = (value: string) => value.replace(/\s+/g, " ").trim();
const canonicalUrl = (path: string) =>
  new URL(path.replace(/^\/+/, ""), `${CANONICAL_SITE_URL}/`).href;

export const GET: APIRoute = async () => {
  const notebooks = await getCollection("notebooks");

  const recipeLinks = [...notebooks]
    .sort(
      (a, b) =>
        a.data.title.localeCompare(b.data.title, "en") ||
        a.data.slug.localeCompare(b.data.slug),
    )
    .map(({ data }) => {
      const title = data.title.replaceAll("[", "\\[").replaceAll("]", "\\]");
      const description = data.description
        ? `: ${singleLine(data.description)}`
        : "";
      const tags = data.tags?.length
        ? ` Tags: ${data.tags.map(singleLine).join(", ")}.`
        : "";
      const markdownUrl = canonicalUrl(`/notebook/${data.slug}.md`);

      return `- [${title}](${markdownUrl})${description}${tags}`;
    });

  const content = [
    "# Forgebook",
    "",
    `> ${SITE.description}`,
    "",
    "Forgebook recipes are authored as Jupyter notebooks and rendered as public recipe pages. For LLM context, prefer the Markdown recipe links below: they contain the notebook narrative and code in a compact format without site navigation or client-side UI.",
    "",
    "Publishing is explicit. Notebook source files live in `notebooks/`, public metadata lives in `registry.yaml`, author profiles live in `authors.yaml`, and topic tags live in `tags.yaml`.",
    "",
    "## Recipes",
    ...recipeLinks,
    "",
    "## Optional",
    `- [Forgebook homepage](${canonicalUrl("/")}): Rendered recipe index for humans, including search and tag filters.`,
    `- [Forgebook RSS feed](${canonicalUrl("/rss.xml")}): Feed of published recipes.`,
    `- [Forgebook source repository](${REPO_URL}): Notebook source, registry metadata, site code, and contribution guidance.`,
    "- [Microsoft Foundry documentation](https://learn.microsoft.com/azure/foundry): Official Microsoft Foundry documentation.",
    "",
  ].join("\n");

  return new Response(content, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
    },
  });
};
