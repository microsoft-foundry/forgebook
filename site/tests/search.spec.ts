import { expect, test } from "@playwright/test";
import { basePath, sitePath } from "./site-path";

test.describe("Recipe search", () => {
  test("returns matching recipes and opens a selected result", async ({ page }) => {
    await page.goto(sitePath("/"));
    await page.getByRole("button", { name: "Search notebooks" }).click();

    const dialog = page.getByRole("dialog", { name: "Search notebooks" });
    const input = page.getByRole("textbox", { name: "Search notebooks" });
    await expect(dialog).toBeVisible();
    await input.fill("agent");

    const firstResult = page.locator(".search-result-item").first();
    await expect(firstResult).toBeVisible();
    await expect(firstResult).toContainText(/agent/i);
    const resultHref = await firstResult.getAttribute("href");
    expect(resultHref).toBeTruthy();
    const resultPath = new URL(resultHref!, page.url()).pathname;
    expect(resultPath).toMatch(
      new RegExp(`${basePath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}/notebook/[^/]+/$`),
    );
    await firstResult.click();

    await expect(page).toHaveURL(
      new RegExp(`${basePath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}/notebook/[^/]+/$`),
    );
    await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
  });

  test("shows an empty state for unmatched queries", async ({ page }) => {
    await page.goto(sitePath("/"));
    await page.getByRole("button", { name: "Search notebooks" }).click();
    const query = "!!!";
    const input = page.getByRole("textbox", { name: "Search notebooks" });
    await input.fill(query);
    await expect(input).toHaveValue(query);

    await expect(page.locator(".search-empty")).toContainText("No results", { timeout: 15000 });
    await expect(page.locator(".search-result-item")).toHaveCount(0);
  });

  test("keyboard selection opens the active result", async ({ page }) => {
    await page.goto(sitePath("/"));
    await page.getByRole("button", { name: "Search notebooks" }).click();
    const input = page.getByRole("textbox", { name: "Search notebooks" });
    await input.fill("agent");
    await expect(page.locator(".search-result-item").first()).toBeVisible();

    await input.press("ArrowDown");
    await expect(page.locator(".search-result-item").first()).toHaveAttribute("data-active", "");
    await input.press("Enter");

    await expect(page).toHaveURL(/\/notebook\/[^/]+\/?$/);
  });

  test("reports when the search index cannot load", async ({ page }) => {
    await page.route("**/pagefind/pagefind.js", (route) => route.abort());
    await page.goto(sitePath("/"));
    await page.getByRole("button", { name: "Search notebooks" }).click();
    await page.getByRole("textbox", { name: "Search notebooks" }).fill("agent");

    await expect(page.locator(".search-empty")).toHaveText("Search is not available");
  });
});
