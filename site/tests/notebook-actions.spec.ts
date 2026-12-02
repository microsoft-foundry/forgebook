import { expect, test } from "@playwright/test";
import { sitePath } from "./site-path";

type TestWindow = Window & { __clipboardWrites?: string[] };

async function installClipboardMock(page: import("@playwright/test").Page) {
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
