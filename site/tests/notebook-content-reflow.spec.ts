import { test, expect, type Page } from "@playwright/test";
import { sitePath } from "./site-path";

// mai-transcribe-2 overflowed through a markdown table and a long inline URL,
// migrate-oyd-to-foundry-iq has the widest markdown table, and acu-dynamic-hitl
// renders wide DataFrame output tables.
const RECIPES = ["mai-transcribe-2", "migrate-oyd-to-foundry-iq", "acu-dynamic-hitl"];
const PHONE_WIDTHS = [320, 360];

async function openRecipe(page: Page, slug: string) {
  await page.goto(sitePath(`/notebook/${slug}/`));
  await page.evaluate(() => document.fonts.ready);
}

test.describe("Notebook content on phones", () => {
  for (const slug of RECIPES) {
    for (const width of PHONE_WIDTHS) {
      test(`${slug} does not scroll sideways at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height: 780 });
        await openRecipe(page, slug);

        const { scrollWidth, clientWidth } = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          clientWidth: document.documentElement.clientWidth,
        }));
        expect(scrollWidth).toBe(clientWidth);
      });
    }
  }

  test("identifiers in a table stay whole and the table scrolls instead", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await openRecipe(page, "mai-transcribe-2");

    const table = page
      .locator(".notebook-table")
      .filter({ has: page.locator("code", { hasText: "MAI_STREAMING_ENDPOINT" }) });
    const identifier = table.locator("code", { hasText: "MAI_STREAMING_ENDPOINT" });
    expect(await identifier.evaluate((el) => el.getClientRects().length)).toBe(1);
    await expect(table).toHaveAttribute("tabindex", "0");
  });

  test("a table that overflows is a named, keyboard-scrollable region only while it overflows", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await openRecipe(page, "migrate-oyd-to-foundry-iq");

    const region = page.getByRole("region", { name: "Table: Error, Cause, Fix" });
    await expect(region).toHaveAttribute("tabindex", "0");

    await region.focus();
    expect(await region.evaluate((el) => el.matches(":focus-visible"))).toBe(true);
    await expect(region).toHaveCSS("outline-style", "solid");
    await expect(region).toHaveCSS("outline-width", "3px");

    await page.keyboard.press("ArrowRight");
    await expect.poll(() => region.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);

    await page.setViewportSize({ width: 1280, height: 900 });
    await expect(page.getByRole("region", { name: "Table: Error, Cause, Fix" })).toHaveCount(0);
    const fittingWrapper = page
      .locator(".notebook-table")
      .filter({ has: page.getByRole("columnheader", { name: "Error", exact: true }) });
    await expect(fittingWrapper).not.toHaveAttribute("tabindex");
  });
});
