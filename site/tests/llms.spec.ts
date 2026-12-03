import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import { parse } from "yaml";
import { sitePath } from "./site-path";

const CANONICAL_SITE_URL = "https://microsoft-foundry.github.io/forgebook";

test("llms.txt lists every recipe in the publishing registry", async ({ page }) => {
  const registry = parse(
    await readFile(new URL("../../registry.yaml", import.meta.url), "utf-8"),
  ) as Array<{ slug: string; title: string }>;
  const response = await page.request.get(sitePath("/llms.txt"));

  expect(response.ok()).toBe(true);
  expect(response.headers()["content-type"]).toContain("text/plain");

  const llmsText = await response.text();
  const recipeLines = llmsText
    .split("\n")
    .filter((line) => line.startsWith("- [") && line.includes("/notebook/") && line.includes(".md):"));
  expect(recipeLines).toHaveLength(registry.length);

  for (const recipe of registry) {
    const title = recipe.title.replaceAll("[", "\\[").replaceAll("]", "\\]");
    const markdownUrl = new URL(
      `notebook/${recipe.slug}.md`,
      `${CANONICAL_SITE_URL}/`,
    ).href;
    expect(llmsText).toContain(`- [${title}](${markdownUrl})`);
  }
});
