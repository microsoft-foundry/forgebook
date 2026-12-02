import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { chromium, type Page } from "playwright";

const appPath = fileURLToPath(new URL("./app.py", import.meta.url));
const extractWorkspaceJs = `
import ast
import pathlib
import sys

tree = ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
names = {"MAX_PHRASES", "MAX_PHRASE_LENGTH", "WORKSPACE_JS"}
assignments = [
    node for node in tree.body if isinstance(node, ast.Assign)
    and all(isinstance(target, ast.Name) and target.id in names for target in node.targets)
]
namespace = {}
exec(compile(ast.Module(body=assignments, type_ignores=[]), sys.argv[1], "exec"), namespace)
sys.stdout.buffer.write(namespace["WORKSPACE_JS"].encode("utf-8"))
`;
const workspaceJs = execFileSync("python", [
  "-c",
  extractWorkspaceJs,
  appPath,
], { encoding: "utf8" });

async function update(page: Page, lines: number) {
  await page.locator("#transcript textarea").evaluate((element, count) => {
    (element as HTMLTextAreaElement).value = Array.from(
      { length: count }, (_, i) => `Synthetic caption line ${i + 1}.`,
    ).join("\n");
  }, lines);
}

async function atBottom(page: Page) {
  await page.waitForFunction(() => {
    const field = document.querySelector<HTMLTextAreaElement>("#transcript textarea")!;
    return field.scrollHeight > field.clientHeight
      && field.scrollHeight - field.clientHeight - field.scrollTop <= 2;
  }, null, { timeout: 3000 });
}

test("live captions follow deltas in both transports; stopped and file text stay readable", async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    for (const width of [1280, 390]) {
      for (const transport of ["gradio", "fastrtc"]) {
        const page = await browser.newPage({ viewport: { width, height: 844 } });
        const errors: Error[] = [];
        page.on("pageerror", error => errors.push(error));
        await page.setContent(`
          <style>textarea { width: 80vw; height: 180px; resize: none; }</style>
          <div id="request-status"><textarea>Live transcript updates are arriving.</textarea></div>
          <div id="transcript"><textarea disabled></textarea></div>
          <div id="composer-bar">${
            transport === "gradio"
              ? '<div id="live-mic-stream"><button class="stop-button">Stop</button></div>'
              : '<div id="live-mic"><div class="input-container"><button aria-label="stop stream">Stop</button></div></div>'
          }</div>
        `);
        await page.evaluate(`(${workspaceJs})()`);
        await update(page, 40);
        await atBottom(page);
        // Status stays unchanged across these deltas; each must reveal the new end.
        for (const lines of [55, 80]) {
          await page.locator("#transcript textarea").evaluate(e => { e.scrollTop = 0; });
          await update(page, lines);
          await atBottom(page);
        }
        // Gradio can replace the textarea during an update.
        await page.locator("#transcript textarea").evaluate(e => {
          const replacement = e.cloneNode() as HTMLTextAreaElement;
          replacement.value = (e as HTMLTextAreaElement).value;
          e.replaceWith(replacement);
        });
        await atBottom(page);
        await page.locator("#composer-bar button").evaluate(e => e.remove());
        await page.locator("#transcript textarea").evaluate(e => { e.scrollTop = 0; });
        await update(page, 100);
        await page.waitForTimeout(500);
        assert.equal(await page.locator("#transcript textarea").evaluate(e => e.scrollTop), 0);

        await page.evaluate(() => {
          document.querySelector<HTMLTextAreaElement>("#request-status textarea")!.value =
            "File transcription complete.";
          const transcript = document.querySelector<HTMLTextAreaElement>("#transcript textarea")!;
          transcript.scrollTop = transcript.scrollHeight;
        });
        await page.waitForFunction(() =>
          document.querySelector<HTMLTextAreaElement>("#transcript textarea")!.scrollTop === 0,
        );
        assert.equal(await page.locator("#transcript textarea").evaluate(e => e.scrollTop), 0);
        await page.locator("#transcript textarea").evaluate(e => { e.scrollTop = 150; });
        await page.waitForTimeout(500);
        assert.equal(await page.locator("#transcript textarea").evaluate(e => e.scrollTop), 150);
        assert.equal(errors.length, 0);
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
});
