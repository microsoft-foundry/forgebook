import { test, expect } from "@playwright/test";
import { basePath, sitePath } from "./site-path";

const HOME = sitePath("/");
const NOTEBOOK = sitePath("/notebook/foundry-agent-part-1/");

test.describe("Site Navigation", () => {
  test("homepage loads correctly", async ({ page }) => {
    await page.goto(HOME);
    await expect(page).toHaveTitle(/Forgebook/);
    await expect(page.getByRole("heading", { name: "Forgebook", level: 1 })).toBeVisible();
  });

  test("notebook card links to notebook page", async ({ page }) => {
    await page.goto(HOME);
    await page.locator("#notebooks-grid").getByRole("link", { name: /Create Your First Agent/ }).click();
    await expect(page).toHaveURL(/\/notebook\/foundry-agent-part-1/);
    await expect(page.getByRole("heading", { name: "Create Your First Agent (Part 1)", level: 1 })).toBeVisible();
  });

  test("notebook card tags stay on one row", async ({ page }) => {
    await page.goto(HOME);

    const rows = page.locator(".notebook-tags-row");
    await expect(rows.first()).toBeVisible();

    const wrappedRows = await rows.evaluateAll((elements) =>
      elements
        .map((row) => {
          const visibleChildren = Array.from(row.children).filter(
            (child) => !(child as HTMLElement).hidden,
          );
          const lineTops = new Set(
            visibleChildren.map((child) => Math.round(child.getBoundingClientRect().top)),
          );
          return {
            text: visibleChildren.map((child) => child.textContent?.trim()).join(" "),
            lineCount: lineTops.size,
          };
        })
        .filter((row) => row.lineCount > 1),
    );

    expect(wrappedRows).toEqual([]);
  });

  test("popular recipes render as a single-row capped carousel", async ({ page }) => {
    await page.goto(HOME);

    const featured = page.getByRole("region", { name: "Featured recipes" });
    await expect(featured).toBeVisible();
    await expect(featured.getByRole("tab", { name: "Popular" })).toHaveAttribute("aria-selected", "true");

    const popular = featured.getByRole("tabpanel", { name: "Popular" });
    await expect(popular).toBeVisible();

    const cards = popular.locator(".fp-card-wrapper");
    const cardCount = await cards.count();
    expect(cardCount).toBeGreaterThan(0);
    expect(cardCount).toBeLessThanOrEqual(6);

    const rowTops = await cards.evaluateAll((elements) =>
      [...new Set(elements.map((element) => Math.round(element.getBoundingClientRect().top)))],
    );
    expect(rowTops).toHaveLength(1);
  });

  test("catalog controls sort, switch views, and filter opt-in", async ({ page }) => {
    await page.goto(HOME);

    const catalog = page.getByRole("region", { name: /All/ });
    const collection = page.locator("#notebooks-grid");
    const recipeCount = await collection.locator(".notebook-card-wrapper").count();
    const filteredTag = "agent-framework";
    const matchingRecipeCount = await collection.locator(".notebook-card-wrapper").evaluateAll(
      (cards, tag) =>
        cards.filter((card) => (card as HTMLElement).dataset.tags?.split(",").includes(tag)).length,
      filteredTag,
    );

    expect(matchingRecipeCount).toBeGreaterThan(0);
    expect(matchingRecipeCount).toBeLessThan(recipeCount);

    await expect(collection).toHaveAttribute("data-view", "grid");
    await catalog.getByRole("button", { name: "List view" }).click();
    await expect(collection).toHaveAttribute("data-view", "list");

    await catalog.getByRole("button", { name: "Sort by views" }).click();
    await expect(catalog.getByRole("button", { name: "Sort by views" })).toHaveAttribute("aria-pressed", "true");
    const sortedViews = await collection.locator(".notebook-card-wrapper").evaluateAll((cards) =>
      cards.map((card) => Number((card as HTMLElement).dataset.views ?? 0)),
    );
    expect(sortedViews[0]).toBe(Math.max(...sortedViews));

    await catalog.locator("summary[aria-label='Filter tags']").click();
    const tagCheckboxes = catalog.locator("[data-tag-checkbox]");
    await expect(tagCheckboxes.first()).not.toBeChecked();

    await catalog.getByLabel(filteredTag).check();
    await expect(page).toHaveURL(new RegExp(`#tag=${filteredTag}`));
    await expect(page.locator("#recipe-count")).toHaveText(`(${matchingRecipeCount})`);

    // Touch screens and phones put a scrim over the page while the menu is open, so close it first.
    await page.keyboard.press("Escape");
    await expect(catalog.locator(".tag-filter-menu")).toBeHidden();

    await catalog.getByRole("button", { name: "Clear tag filters" }).click();
    await expect(page.locator("#recipe-count")).toHaveText(`(${recipeCount})`);
    await expect(catalog.getByRole("button", { name: "Clear tag filters" })).toBeHidden();
  });

  test("tapping outside the open tag menu on a touch screen closes it without opening a recipe", async ({
    page,
    hasTouch,
  }) => {
    test.skip(!hasTouch, "A mouse click outside the menu keeps its normal behaviour.");
    await page.goto(HOME);

    const catalog = page.getByRole("region", { name: /All/ });
    const menu = catalog.locator(".tag-filter-menu");
    await catalog.locator("summary[aria-label='Filter tags']").click();
    await expect(menu).toBeVisible();

    // A point on a recipe card link that the menu and the sticky header leave uncovered.
    const point = await page.evaluate(() => {
      const menuRect = document.querySelector(".tag-filter-menu")!.getBoundingClientRect();
      const headerBottom = document.querySelector("header.site-header")!.getBoundingClientRect().bottom;
      for (const link of document.querySelectorAll<HTMLElement>("#notebooks-grid .notebook-card-wrapper a[href]")) {
        const r = link.getBoundingClientRect();
        const x = r.left + r.width / 2;
        for (let y = Math.max(r.top, headerBottom) + 4; y < Math.min(r.bottom, innerHeight) - 4; y += 8) {
          const inMenu = x >= menuRect.left && x <= menuRect.right && y >= menuRect.top && y <= menuRect.bottom;
          if (!inMenu) return { x, y };
        }
      }
      return null;
    });
    expect(point).not.toBeNull();

    await page.touchscreen.tap(point!.x, point!.y);
    await expect(menu).toBeHidden();
    const navigated = await page.waitForURL(/\/notebook\//, { timeout: 1500 }).then(
      () => true,
      () => false,
    );
    expect(navigated).toBe(false);
  });

  test("the tag menu opens fully on screen on a short laptop display", async ({ page, isMobile }) => {
    test.skip(isMobile, "Phones and tablets keep their device viewport.");
    await page.setViewportSize({ width: 1366, height: 640 });
    await page.goto(HOME);

    const catalog = page.getByRole("region", { name: /All/ });
    const trigger = catalog.locator("summary[aria-label='Filter tags']");
    const menu = catalog.locator(".tag-filter-menu");
    await trigger.click();
    await expect(menu).toBeVisible();

    await expect
      .poll(() => menu.evaluate((el) => Math.round(el.getBoundingClientRect().bottom) <= window.innerHeight))
      .toBe(true);
    const headerBottom = await page.locator("header.site-header").evaluate((el) => el.getBoundingClientRect().bottom);
    expect(await trigger.evaluate((el) => el.getBoundingClientRect().top)).toBeGreaterThanOrEqual(headerBottom);
  });

  test("recipe pages do not scroll sideways at tablet landscape width", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));
    await page.evaluate(() => document.fonts.ready);

    const { scrollWidth, clientWidth } = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    expect(scrollWidth).toBe(clientWidth);
  });

  test("header icon buttons take taps across a 44px band on touch screens", async ({ page, hasTouch }) => {
    test.skip(!hasTouch, "Mouse layouts keep the compact hit areas.");
    await page.goto(HOME);

    const reachable = await page.evaluate(() =>
      ["#search-button", "#theme-toggle", "a[aria-label='RSS Feed']"].map((selector) => {
        const button = document.querySelector(selector)!;
        const r = button.getBoundingClientRect();
        const x = r.left + r.width / 2;
        const y = r.top + r.height / 2;
        return [y - 21, y + 21].every((probe) => button.contains(document.elementFromPoint(x, probe)));
      }),
    );
    expect(reachable).toEqual([true, true, true]);
  });

  test("the search shortcut hint names the platform's modifier and is hidden on touch screens", async ({
    page,
    hasTouch,
  }) => {
    await page.goto(HOME);
    const hint = page.locator(".search-shortcut");

    if (hasTouch) {
      await expect(hint).toBeHidden();
      return;
    }

    const apple = await page.evaluate(() => {
      const nav = navigator as Navigator & { userAgentData?: { platform?: string } };
      return /mac|iphone|ipad|ipod/i.test(nav.userAgentData?.platform || nav.platform || "");
    });
    await expect(hint).toHaveText(apple ? "⌘K" : "CtrlK");
  });

  test("homepage avoids page-level horizontal overflow", async ({ page }) => {
    await page.goto(HOME);

    const hasHorizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(hasHorizontalOverflow).toBe(false);
  });

  test("notebook page has action buttons", async ({ page }) => {
    await page.goto(NOTEBOOK);
    await expect(page.getByRole("link", { name: "Open in GitHub" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Open options" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Copy page" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Markdown options" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Share", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Share options" })).toBeVisible();
  });

  test("header navigation works", async ({ page }) => {
    await page.goto(NOTEBOOK);
    await page.getByRole("link", { name: "Forgebook" }).click();
    await expect(page).toHaveURL(new RegExp(`${basePath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}/?$`));
  });

  test("GitHub link points to correct repo", async ({ page }) => {
    await page.goto(HOME);
    const githubLink = page.getByRole("link", { name: "View on GitHub" });
    await expect(githubLink).toHaveAttribute("href", "https://github.com/microsoft-foundry/forgebook");
  });

  test("footer exposes public repository and legal links", async ({ page }) => {
    await page.goto(HOME);

    const footer = page.locator("footer");
    await expect(footer.getByRole("link", { name: "GitHub" })).toHaveAttribute("href", "https://github.com/microsoft-foundry/forgebook");
    await expect(footer.getByRole("link", { name: "License" })).toHaveAttribute("href", "https://github.com/microsoft-foundry/forgebook/blob/main/LICENSE");
    await expect(footer.getByRole("link", { name: "Code of Conduct" })).toHaveAttribute("href", "https://github.com/microsoft-foundry/forgebook/blob/main/CODE_OF_CONDUCT.md");
    await expect(footer.getByRole("link", { name: "Security" })).toHaveAttribute("href", "https://github.com/microsoft-foundry/forgebook/blob/main/SECURITY.md");
    await expect(footer.getByRole("link", { name: "Support" })).toHaveAttribute("href", "https://github.com/microsoft-foundry/forgebook/blob/main/SUPPORT.md");
    await expect(footer.getByRole("link", { name: "Privacy" })).toHaveAttribute("href", "https://privacy.microsoft.com/privacystatement");
    await expect(footer.getByRole("link", { name: "Terms of Use" })).toHaveAttribute("href", "https://www.microsoft.com/legal/terms-of-use");
    await expect(footer.getByRole("link", { name: "Trademarks" })).toHaveAttribute("href", "https://www.microsoft.com/legal/intellectualproperty/trademarks");

    const heights = await footer.getByRole("link").evaluateAll((links) =>
      links.map((link) => link.getBoundingClientRect().height),
    );
    expect(Math.min(...heights)).toBeGreaterThanOrEqual(24);
  });
});
