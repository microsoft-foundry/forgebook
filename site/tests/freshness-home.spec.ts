import { test, expect, type Page } from "@playwright/test";
import { sitePath } from "./site-path";

const HOME = sitePath("/");
const CARD_NAME = /^.+?(, new)?, (published|updated|revised) \d{4}-\d{2}-\d{2}\.( By .+\.)?$/;
// A recipe added in a preview has no history on the pinned base, so its card has no date or status.
const UNDATED_CARD_NAME = /^(?!.*, (new|published|updated|revised)\b).+\.( By .+\.)?$/;

// Freshness depends on the build date, so each test reads which module state this build rendered.
const touchScreen = (page: Page) => page.evaluate(() => matchMedia("(hover: none)").matches);
const catalogTop = (page: Page) =>
  page.evaluate(() => document.getElementById("all-recipes-heading")!.getBoundingClientRect().top + scrollY);

test.describe("Recipe freshness on the homepage", () => {
  test("featured tabs switch in place and follow the keyboard", async ({ page }) => {
    await page.goto(HOME);
    const featured = page.getByRole("region", { name: "Featured recipes" });
    test.skip((await featured.count()) === 0, "Popular is not shown in this build");

    const preview = featured.getByRole("tab", { name: "In this PR", exact: true });
    const popular = featured.getByRole("tab", { name: "Popular", exact: true });
    const fresh = featured.getByRole("tab", { name: "New and updated", exact: true });
    const hasPreview = await preview.isVisible();
    const first = hasPreview ? preview : popular;
    await expect(featured.getByRole("tab")).toHaveCount(hasPreview ? 3 : 2);
    await expect(first).toHaveAttribute("aria-selected", "true");
    await expect(first).toHaveAttribute("tabindex", "0");
    await expect(fresh).toHaveAttribute("tabindex", "-1");
    await expect(featured.getByRole("tabpanel")).toHaveCount(1);
    if (hasPreview) await popular.click();
    await expect(featured.getByRole("tabpanel", { name: "Popular", exact: true })).toBeVisible();
    await expect(page.locator("#fp-panel-fresh")).toBeHidden();

    const before = await catalogTop(page);
    await fresh.click();
    await expect(fresh).toHaveAttribute("aria-selected", "true");
    await expect(featured.getByRole("tabpanel")).toHaveCount(1);
    const freshPanel = featured.getByRole("tabpanel", { name: "New and updated", exact: true });
    await expect(freshPanel).toBeVisible();
    await expect(page.locator("#fp-panel-popular")).toBeHidden();
    expect(Math.abs((await catalogTop(page)) - before)).toBeLessThan(0.5);

    await expect(freshPanel.locator(".notebook-popularity")).toHaveCount(0);
    const items = await freshPanel.locator(".notebook-card").evaluateAll((cards) =>
      cards.map((card) => ({
        date: card.querySelector("time")?.dateTime ?? "",
        status: (card.querySelector("[data-status]") as HTMLElement | null)?.dataset.status,
      })),
    );
    if (items.length === 0) {
      await expect(freshPanel).toHaveText("No new or updated recipes in the last 30 days.");
      await expect(freshPanel).toHaveAttribute("tabindex", "0");
    } else {
      expect(items.every((item) => item.status === "new" || item.status === "updated")).toBe(true);
      expect(items.map((item) => item.date)).toEqual(items.map((item) => item.date).sort().reverse());
    }

    await fresh.focus();
    for (const [key, expected] of [
      ["ArrowLeft", popular],
      ["ArrowLeft", hasPreview ? preview : fresh],
      ["ArrowRight", popular],
      ["End", fresh],
      ["Home", first],
    ] as const) {
      await page.keyboard.press(key);
      await expect(expected).toBeFocused();
      await expect(expected).toHaveAttribute("aria-selected", "true");
      await expect(featured.getByRole("tabpanel")).toHaveCount(1);
    }
    await page.keyboard.press("Tab");
    const selectedList = featured.getByRole("tabpanel").getByRole("list");
    await expect(selectedList).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(selectedList.getByRole("link").first()).toBeFocused();
  });

  test("PR recipes lead the default catalog, including after switching back from views", async ({ page }) => {
    await page.goto(HOME);
    const catalog = page.getByRole("region", { name: /All/ });
    const cards = catalog.getByRole("link");
    const preview = page.getByRole("list", { name: "Recipes in this PR" });
    const hrefs = (links: typeof cards) => links.evaluateAll((items) => items.map((item) => item.getAttribute("href")));
    if (!/\/preview\/pr-\d+\/$/.test(HOME)) {
      await expect(preview).toHaveCount(0);
      return;
    }
    const undated = await hrefs(cards.filter({ hasNot: page.locator("time") }));
    if (!undated.length && !(await preview.count())) return;
    await expect(preview).toBeVisible();
    const pinned = await hrefs(preview.getByRole("link"));
    expect(pinned.length).toBeGreaterThan(0);
    expect(pinned.slice(0, undated.length)).toEqual(undated);
    expect((await hrefs(cards)).slice(0, pinned.length)).toEqual(pinned);
    await catalog.getByRole("button", { name: "Sort by views" }).click();
    await catalog.getByRole("button", { name: "Sort by date" }).click();
    expect((await hrefs(cards)).slice(0, pinned.length)).toEqual(pinned);
  });

  test("one legend explains the marks, pinned under the header on touch screens", async ({ page }) => {
    await page.goto(HOME);
    const marks = await page.locator("[data-status]").count();
    const legend = page.locator(".freshness-legend");
    if (marks === 0) {
      await expect(legend).toHaveCount(0);
      return;
    }
    await expect(legend.filter({ visible: true })).toHaveCount(1);
    await expect(page.getByText("New or updated in the last 30 days")).toHaveCount(1);

    const layout = () =>
      page.evaluate(() => {
        const strip = document.querySelector<HTMLElement>(".fp-browse > .fp-legend")!;
        const key = strip.querySelector(".freshness-legend")!.getBoundingClientRect();
        const box = strip.getBoundingClientRect();
        const anchor = document.querySelector(".fp-section > :is(.fp-tabs, .fp-section-title)")!.getBoundingClientRect();
        const header = document.querySelector("header.site-header")!.getBoundingClientRect();
        const card = document.querySelector(".fp-section .notebook-card")?.getBoundingClientRect();
        return {
          sameRow: Math.abs((key.top + key.bottom) / 2 - (anchor.top + anchor.bottom) / 2) <= 1.5 && key.left >= anchor.right + 8,
          ownLine: box.top >= anchor.bottom - 0.5,
          gap: box.top - anchor.bottom,
          rightEdge: key.right - document.querySelector(".fp-browse")!.getBoundingClientRect().right,
          sticky: getComputedStyle(strip).position === "sticky",
          belowHeader: box.top - header.bottom,
          clearOfCard: !card || box.bottom <= card.top - 2,
          stuck: strip.hasAttribute("data-stuck"),
          hairline: getComputedStyle(strip).borderBottomColor !== "rgba(0, 0, 0, 0)",
        };
      });

    const rest = await layout();
    expect(Math.abs(rest.rightEdge)).toBeLessThanOrEqual(1);
    if (!(await touchScreen(page))) {
      expect(rest.sameRow).toBe(true);
      expect(rest.sticky).toBe(false);
      return;
    }

    expect(rest.ownLine && rest.sticky && rest.clearOfCard && !rest.stuck).toBe(true);
    expect(Math.abs(rest.gap)).toBeLessThanOrEqual(0.5);

    await page.evaluate(() => {
      const header = document.querySelector("header.site-header")!.getBoundingClientRect().bottom;
      const catalog = document.getElementById("notebooks-grid")!.getBoundingClientRect().top + scrollY;
      scrollTo({ top: catalog - header + 40, behavior: "instant" });
    });
    await expect.poll(async () => (await layout()).stuck).toBe(true);
    await expect.poll(async () => (await layout()).hairline).toBe(true);
    expect(Math.abs((await layout()).belowHeader)).toBeLessThanOrEqual(1);

    await page.evaluate(() => scrollTo({ top: 0, behavior: "instant" }));
    await expect.poll(async () => (await layout()).stuck).toBe(false);
  });

  test("status tooltips open whole inside the carousel and Esc dismisses them", async ({ page }) => {
    await page.goto(HOME);
    test.skip(await touchScreen(page), "Touch screens show no tooltips");
    const panelId = await page.evaluate(
      () => [...document.querySelectorAll(".fp-tab-panel")].find((panel) => panel.querySelector("[data-tooltip]"))?.id ?? null,
    );
    test.skip(panelId === null, "No featured card carries a status mark in this build");
    if (panelId) await page.locator(`[aria-controls="${panelId}"]`).click();

    const marks = await page.evaluate(() => {
      const panel = document.querySelector(".fp-tab-panel:not([data-inactive])")!;
      const shell = panel.querySelector(".fp-carousel-shell")!.getBoundingClientRect();
      return [...panel.querySelectorAll("[data-tooltip]")]
        .map((mark, index) => {
          const box = mark.getBoundingClientRect();
          return { index, x: Math.max(box.left, shell.left) + 6, y: (box.top + box.bottom) / 2, shown: box.left < shell.right - 12 && box.right > shell.left + 12 };
        })
        .filter((mark) => mark.shown);
    });
    expect(marks.length).toBeGreaterThan(0);

    const tooltip = (index: number) =>
      page.evaluate((at) => {
        const panel = document.querySelector(".fp-tab-panel:not([data-inactive])")!;
        const el = panel.querySelectorAll<HTMLElement>("[data-tooltip]")[at];
        const tip = getComputedStyle(el, "::after");
        const box = el.getBoundingClientRect();
        const width = parseFloat(tip.width) + (tip.boxSizing === "border-box" ? 0 : parseFloat(tip.paddingLeft) + parseFloat(tip.paddingRight));
        const height = parseFloat(tip.height) + (tip.boxSizing === "border-box" ? 0 : parseFloat(tip.paddingTop) + parseFloat(tip.paddingBottom));
        const nudge = parseFloat(el.style.getPropertyValue("--tip-nudge")) || 0;
        const left = box.left + parseFloat(getComputedStyle(el).borderLeftWidth) + parseFloat(tip.left) + nudge;
        const bottom = box.bottom - parseFloat(tip.bottom);
        const rect = { left, right: left + width, top: bottom - height, bottom };
        const hit = (x: number, y: number) => {
          const found = document.elementFromPoint(x, y);
          return found === el || el.contains(found);
        };
        const midX = (rect.left + rect.right) / 2;
        const midY = (rect.top + rect.bottom) / 2;
        const shell = panel.querySelector(".fp-carousel-shell")!.getBoundingClientRect();
        return {
          opacity: tip.opacity,
          inside: [hit(rect.left + 3, midY), hit(rect.right - 3, midY), hit(midX, rect.top + 2), hit(midX, rect.bottom - 2)],
          withinShell: rect.left >= shell.left - 0.5 && rect.right <= shell.right + 0.5,
        };
      }, index);

    for (const mark of marks) {
      await page.mouse.move(mark.x, mark.y);
      await expect.poll(async () => (await tooltip(mark.index)).opacity).toBe("1");
      const shown = await tooltip(mark.index);
      expect(shown.inside, JSON.stringify(shown)).toEqual([true, true, true, true]);
      expect(shown.withinShell, JSON.stringify(shown)).toBe(true);

      await page.keyboard.press("Escape");
      await expect.poll(async () => (await tooltip(mark.index)).opacity).toBe("0");
      await page.mouse.move(1, 1);
    }
  });

  test("cards name themselves by title, status, date and authors", async ({ page }) => {
    await page.goto(HOME);
    const catalog = page.getByRole("region", { name: /All/ });
    const cards = page.locator("#notebooks-grid .notebook-card");
    const names = () =>
      cards.evaluateAll((links) =>
        links.map((link) => ({
          name: document.getElementById(link.getAttribute("aria-labelledby") ?? "")?.textContent ?? "",
          status: (link.querySelector("[data-status]") as HTMLElement | null)?.dataset.status ?? null,
          dated: link.querySelector("time") !== null,
        })),
      );

    const grid = await names();
    for (const card of grid) {
      expect(card.name).toMatch(card.dated ? CARD_NAME : UNDATED_CARD_NAME);
      expect(card.name).toContain(" By ");
      expect(card.name.includes(", new,")).toBe(card.status === "new");
      if (card.status === "updated") expect(card.name).toContain(", updated ");
    }
    await expect(cards.first()).toHaveAccessibleName(grid[0].name);
    await expect(cards.first()).toHaveAccessibleDescription(/\S/);

    const popular = page.locator("#fp-popular .notebook-card").first();
    if (await popular.count()) await expect(popular).toHaveAccessibleDescription(/^\S+ views\b/);

    // List rows hide the byline, so the names drop the authors until the grid returns.
    await catalog.getByRole("button", { name: "List view" }).click();
    const list = await names();
    expect(list.map((card) => card.name)).toEqual(grid.map((card) => card.name.replace(/ By .+\.$/, "")));
    await catalog.getByRole("button", { name: "Grid view" }).click();
    expect((await names()).map((card) => card.name)).toEqual(grid.map((card) => card.name));
  });
});
