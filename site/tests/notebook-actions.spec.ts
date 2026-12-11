import { expect, test, type Locator, type Page } from "@playwright/test";
import { sitePath } from "./site-path";

type TestWindow = Window & { __clipboardWrites?: string[] };

const MENU_VIEWPORT_GUTTER = 16;

const ACTION_MENUS = [
  { toggle: "Open options", item: "Open in VS Code for the Web" },
  { toggle: "Markdown options", item: "Copy in Markdown" },
  { toggle: "Share options", item: "Copy Link" },
] as const;

const PHONE_VIEWPORTS = [
  { name: "Galaxy S24 portrait", width: 360, height: 780 },
  { name: "Galaxy S24 landscape", width: 780, height: 360 },
  { name: "small phone", width: 320, height: 640 },
] as const;

function actionMenu(page: Page, item: string): Locator {
  return page.getByRole("menu").filter({ has: page.getByRole("menuitem", { name: item, exact: true }) });
}

async function expectInsideViewport(menu: Locator) {
  await expect(menu).toBeVisible();
  await expect.poll(() =>
    menu.evaluate((el, gutter) => {
      const box = el.getBoundingClientRect();
      const viewportWidth = document.documentElement.clientWidth;
      return box.left >= gutter - 0.5 && box.right <= viewportWidth - gutter + 0.5;
    }, MENU_VIEWPORT_GUTTER),
  ).toBe(true);
}

async function installClipboardMock(page: Page) {
  await page.addInitScript(() => {
    const state = window as TestWindow;
    state.__clipboardWrites = [];
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (text: string) => {
          state.__clipboardWrites?.push(text);
        },
      },
    });
  });
}

test.describe("Notebook actions", () => {
  for (const viewport of PHONE_VIEWPORTS) {
    test(`keeps every action menu inside the viewport on a ${viewport.name}`, async ({ page }) => {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await page.goto(sitePath("/notebook/mai-transcribe-2/"));

      for (const { toggle, item } of ACTION_MENUS) {
        const toggleButton = page.getByRole("button", { name: toggle, exact: true });
        await toggleButton.click();
        await expectInsideViewport(actionMenu(page, item));
        await toggleButton.click();
        await expect(actionMenu(page, item)).toBeHidden();
      }
    });
  }

  test("keeps Share options inside the viewport when the phone rotates", async ({ page }) => {
    await page.setViewportSize({ width: 780, height: 360 });
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));
    const toggle = page.getByRole("button", { name: "Share options", exact: true });
    await toggle.click();
    const menu = actionMenu(page, "Copy Link");

    for (const viewport of [PHONE_VIEWPORTS[0], PHONE_VIEWPORTS[2], PHONE_VIEWPORTS[1]]) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await expectInsideViewport(menu);
    }

    // Back in landscape there is room again, so Share returns to its right-aligned placement.
    const toggleRight = await toggle.evaluate((el) => el.getBoundingClientRect().right);
    await expect.poll(() => menu.evaluate((el) => el.getBoundingClientRect().right)).toBeCloseTo(toggleRight, 0);
  });

  test("wires each menu button to the menu it opens", async ({ page }) => {
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));

    for (const { toggle: name } of ACTION_MENUS) {
      const toggle = page.getByRole("button", { name, exact: true });
      await expect(toggle).toHaveAttribute("aria-haspopup", "menu");
      await expect(toggle).toHaveAttribute("aria-expanded", "false");

      await toggle.click();
      const menu = page.getByRole("menu", { name, exact: true });
      await expect(menu).toBeVisible();
      await expect(toggle).toHaveAttribute("aria-expanded", "true");
      await expect(toggle).toHaveAttribute("aria-controls", (await menu.getAttribute("id")) ?? "");
      await toggle.click();
      await expect(menu).toBeHidden();
    }
  });

  test("moves focus through a menu with the arrow keys, Home and End, and Esc returns to its button", async ({ page }) => {
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));
    const toggle = page.getByRole("button", { name: "Share options", exact: true });
    const menu = page.getByRole("menu", { name: "Share options", exact: true });
    const items = menu.getByRole("menuitem");

    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(menu).toBeVisible();
    await expect(items.first()).toBeFocused();

    await page.keyboard.press("ArrowDown");
    await expect(items.nth(1)).toBeFocused();
    await page.keyboard.press("End");
    await expect(items.last()).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(items.first()).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(items.last()).toBeFocused();
    await page.keyboard.press("Home");
    await expect(items.first()).toBeFocused();

    await page.keyboard.press("Escape");
    await expect(menu).toBeHidden();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toBeFocused();
  });

  test("opens every menu from its button with Space, ArrowDown and ArrowUp", async ({ page }) => {
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));

    for (const { toggle: name } of ACTION_MENUS) {
      const toggle = page.getByRole("button", { name, exact: true });
      const menu = page.getByRole("menu", { name, exact: true });
      const items = menu.getByRole("menuitem");

      await toggle.focus();
      await page.keyboard.press("Space");
      await expect(items.first()).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(toggle).toBeFocused();

      await page.keyboard.press("ArrowUp");
      await expect(items.last()).toBeFocused();
      await page.keyboard.press("Escape");

      await page.keyboard.press("ArrowDown");
      await expect(items.first()).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(menu).toBeHidden();
      await expect(toggle).toBeFocused();
    }
  });

  test("closes a menu on Tab and continues to the next control, or back to its button on Shift+Tab", async ({ page }) => {
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));
    const toggle = page.getByRole("button", { name: "Markdown options", exact: true });
    const menu = page.getByRole("menu", { name: "Markdown options", exact: true });

    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(menu).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(menu).toBeHidden();
    await expect(page.getByRole("button", { name: "Share", exact: true })).toBeFocused();

    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(menu).toBeVisible();
    await page.keyboard.press("Shift+Tab");
    await expect(menu).toBeHidden();
    await expect(toggle).toBeFocused();
  });

  test("gives touch screens 44px targets and keeps the mouse layout compact", async ({ page }) => {
    await page.goto(sitePath("/notebook/mai-transcribe-2/"));
    const coarsePointer = await page.evaluate(() => matchMedia("(pointer: coarse)").matches);
    const primary = page.getByRole("button", { name: "Share", exact: true });
    const toggle = page.getByRole("button", { name: "Share options", exact: true });
    await toggle.click();
    const itemHeights = await page
      .getByRole("menu", { name: "Share options", exact: true })
      .getByRole("menuitem")
      .evaluateAll((items) => items.map((item) => item.getBoundingClientRect().height));
    const toggleHeight = (await toggle.boundingBox())?.height ?? 0;
    const primaryHeight = (await primary.boundingBox())?.height ?? 0;

    expect(primaryHeight).toBeCloseTo(toggleHeight, 0);
    if (coarsePointer) {
      expect(toggleHeight).toBeGreaterThanOrEqual(44);
      for (const height of itemHeights) expect(height).toBeGreaterThanOrEqual(44);
    } else {
      expect(toggleHeight).toBeCloseTo(40, 0);
      for (const height of itemHeights) expect(height).toBeLessThan(44);
    }
  });

  test("copies the Markdown response to the clipboard", async ({ page }) => {
    const markdown = "# Sample recipe\n\nCopied from the Markdown route.";
    await installClipboardMock(page);
    await page.route("**/notebook/foundry-agent-part-1.md", (route) =>
      route.fulfill({ status: 200, contentType: "text/markdown", body: markdown }),
    );
    await page.goto(sitePath("/notebook/foundry-agent-part-1/"));

    await page.getByRole("button", { name: "Copy page" }).click();
    await expect(page.locator("#copy-btn-text")).toHaveText("Copied!");
    await expect.poll(() =>
      page.evaluate(() => (window as TestWindow).__clipboardWrites),
    ).toEqual([markdown]);
  });

  test("does not copy an unsuccessful Markdown response and reports the failure", async ({ page }) => {
    await installClipboardMock(page);
    await page.route("**/notebook/foundry-agent-part-1.md", (route) =>
      route.fulfill({ status: 503, body: "temporarily unavailable" }),
    );
    await page.goto(sitePath("/notebook/foundry-agent-part-1/"));

    await page.getByRole("button", { name: "Copy page" }).click();
    await expect(page.locator("#copy-btn-text")).toHaveText("Copy failed");
    await expect(page.evaluate(() => (window as TestWindow).__clipboardWrites)).resolves.toEqual([]);
  });
});
