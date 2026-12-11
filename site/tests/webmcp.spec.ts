import { expect, test } from "@playwright/test";
import { sitePath } from "./site-path";

const HOME = sitePath("/");
const NOTEBOOK = sitePath("/notebook/foundry-agent-part-1/");

type NativeTool = {
  name: string;
  execute: (input?: { query?: string; slug?: string }) => Promise<unknown>;
};

type TestWindow = Omit<Window, "__forgebookTelemetryTestCapture"> & {
  __forgebookNativeTools?: NativeTool[];
  __forgebookNativeReady?: Promise<unknown>;
  __forgebookUnhandledRejections?: string[];
  __forgebookTelemetryTestCapture?: Array<{
    data?: {
      baseType?: string;
      baseData?: {
        name?: string;
        properties?: Record<string, unknown>;
      };
    };
  }>;
};

async function installNativeMock(
  page: import("@playwright/test").Page,
  rejectedTool?: string,
) {
  await page.addInitScript((toolToReject) => {
    const state = window as TestWindow;
    state.__forgebookNativeTools = [];
    state.__forgebookUnhandledRejections = [];
    state.__forgebookTelemetryTestCapture = [];
    window.addEventListener("unhandledrejection", (event) => {
      state.__forgebookUnhandledRejections?.push(String(event.reason));
    });

    Object.defineProperty(document, "modelContext", {
      configurable: true,
      value: {
        registerTool(tool: NativeTool) {
          state.__forgebookNativeTools?.push(tool);
          return tool.name === toolToReject
            ? Promise.reject(new Error("registration rejected"))
            : Promise.resolve();
        },
        waitForToolsUntil(ready: Promise<unknown>) {
          state.__forgebookNativeReady = ready;
        },
      },
    });
  }, rejectedTool);
}

test.describe("WebMCP", () => {
  test("registers native tools asynchronously and returns native result values", async ({ page }) => {
    await installNativeMock(page);
    await page.goto(HOME);

    const result = await page.evaluate(async () => {
      const state = window as TestWindow;
      await state.__forgebookNativeReady;
      const tools = state.__forgebookNativeTools || [];
      const info = tools.find((tool) => tool.name === "get_current_page_info");
      return {
        names: tools.map((tool) => tool.name),
        value: await info?.execute(),
      };
    });

    expect(result.names).toEqual([
      "list_recipes",
      "search_recipes",
      "get_page_content",
      "navigate_to_recipe",
      "get_current_page_info",
    ]);
    expect(typeof result.value).toBe("string");
    expect(JSON.parse(result.value as string)).toMatchObject({
      isRecipePage: false,
    });
  });

  test("explains that recipe discovery is available from the homepage", async ({ page }) => {
    await installNativeMock(page);
    await page.goto(NOTEBOOK);

    const results = await page.evaluate(async () => {
      const state = window as TestWindow;
      await state.__forgebookNativeReady;
      const tools = state.__forgebookNativeTools || [];
      const list = tools.find((tool) => tool.name === "list_recipes");
      const search = tools.find((tool) => tool.name === "search_recipes");
      return {
        list: await list?.execute(),
        search: await search?.execute({ query: "agent" }),
      };
    });

    expect(results.list).toContain("homepage");
    expect(results.search).toContain("homepage");
  });

  test("lists and searches recipes on the homepage and navigates to a selected recipe", async ({ page }) => {
    await installNativeMock(page);
    await page.goto(HOME);

    const recipes = await page.evaluate(async () => {
      const state = window as TestWindow;
      await state.__forgebookNativeReady;
      const tools = state.__forgebookNativeTools || [];
      const list = tools.find((tool) => tool.name === "list_recipes");
      const search = tools.find((tool) => tool.name === "search_recipes");
      return {
        list: await list?.execute(),
        search: await search?.execute({ query: "agent" }),
      };
    });

    const listedRecipes = JSON.parse(recipes.list as string) as Array<{ slug: string }>;
    const searchedRecipes = JSON.parse(recipes.search as string) as Array<{ slug: string }>;
    expect(listedRecipes.length).toBeGreaterThan(0);
    expect(searchedRecipes.length).toBeGreaterThan(0);
    expect(searchedRecipes.every((recipe) => listedRecipes.some(({ slug }) => slug === recipe.slug))).toBe(true);

    const target = searchedRecipes[0].slug;
    await page.evaluate(async (slug) => {
      const state = window as TestWindow;
      const navigate = state.__forgebookNativeTools?.find((tool) => tool.name === "navigate_to_recipe");
      await navigate?.execute({ slug });
    }, target);
    await expect(page).toHaveURL(new RegExp(`/notebook/${target}/?$`));
  });

  test("logs async registration failures without unhandled rejections", async ({ page }) => {
    const warnings: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "warning") warnings.push(message.text());
    });
    await installNativeMock(page, "search_recipes");
    await page.goto(HOME);

    const state = await page.evaluate(async () => {
      const testWindow = window as TestWindow;
      await testWindow.__forgebookNativeReady;
      await new Promise((resolve) => setTimeout(resolve, 0));
      return {
        registrationCount: testWindow.__forgebookNativeTools?.length || 0,
        unhandled: testWindow.__forgebookUnhandledRejections || [],
      };
    });

    expect(state.registrationCount).toBe(5);
    expect(state.unhandled).toEqual([]);
    expect(warnings).toContainEqual(
      expect.stringContaining('Failed to register tool "search_recipes"'),
    );
  });

  test("tracks WebMCP availability and tool calls without recording search text", async ({ page }) => {
    await installNativeMock(page);
    await page.goto(HOME);
    await page.waitForFunction(() =>
      (window as TestWindow).__forgebookTelemetryTestCapture?.some(
        (item) => item.data?.baseData?.name === "WebMcpAvailable",
      ),
    );

    const query = "do not log this";
    await page.evaluate(async (searchQuery) => {
      const state = window as TestWindow;
      const search = state.__forgebookNativeTools?.find((tool) => tool.name === "search_recipes");
      await search?.execute({ query: searchQuery });
    }, query);
    await page.waitForFunction(() =>
      (window as TestWindow).__forgebookTelemetryTestCapture?.some(
        (item) => item.data?.baseData?.name === "WebMcpToolCall",
      ),
    );

    const events = await page.evaluate(() => {
      const state = window as TestWindow;
      return state.__forgebookTelemetryTestCapture
        ?.map((item) => item.data?.baseData)
        .filter((item) => item?.name === "WebMcpAvailable" || item?.name === "WebMcpToolCall");
    });
    const available = events?.find((event) => event?.name === "WebMcpAvailable");
    const searchCall = events?.find(
      (event) => event?.name === "WebMcpToolCall" && event.properties?.tool === "search_recipes",
    );

    expect(available?.properties).toMatchObject({ registeredTools: 5, failedTools: 0 });
    expect(searchCall?.properties).toMatchObject({
      tool: "search_recipes",
      outcome: "success",
      queryLength: query.length,
    });
    expect(searchCall?.properties).not.toHaveProperty("query");
    expect(JSON.stringify(events)).not.toContain(query);
  });

  test("marks navigation and following telemetry as agent-driven", async ({ page }) => {
    await installNativeMock(page);
    await page.goto(HOME);
    await page.evaluate(async () => {
      const state = window as TestWindow;
      const navigate = state.__forgebookNativeTools?.find((tool) => tool.name === "navigate_to_recipe");
      await navigate?.execute({ slug: "foundry-agent-part-1" });
    });
    await expect(page).toHaveURL(/\/notebook\/foundry-agent-part-1\/?$/);
    await page.waitForFunction(() =>
      (window as TestWindow).__forgebookTelemetryTestCapture?.some(
        (item) => item.data?.baseType === "PageviewData",
      ),
    );

    const pageViewProperties = await page.evaluate(() => {
      const state = window as TestWindow;
      return state.__forgebookTelemetryTestCapture
        ?.find((item) => item.data?.baseType === "PageviewData")
        ?.data?.baseData?.properties;
    });
    expect(pageViewProperties).toMatchObject({
      page: expect.stringContaining("/notebook/foundry-agent-part-1/"),
      agentDriven: "true",
    });

    await page.evaluate(async () => {
      const state = window as TestWindow;
      const info = state.__forgebookNativeTools?.find((tool) => tool.name === "get_current_page_info");
      await info?.execute();
    });
    const toolProperties = await page.evaluate(() => {
      const state = window as TestWindow;
      return state.__forgebookTelemetryTestCapture
        ?.find((item) => item.data?.baseData?.name === "WebMcpToolCall")
        ?.data?.baseData?.properties;
    });
    expect(toolProperties).toMatchObject({ tool: "get_current_page_info", agentDriven: "true" });
  });

  test("does not load the legacy WebMCP widget", async ({ page }) => {
    const requests: string[] = [];
    page.on("request", (request) => requests.push(request.url()));
    await page.goto(NOTEBOOK);
    await page.waitForLoadState("networkidle");

    expect(requests.some((url) => url.endsWith("/webmcp.js"))).toBe(false);
    expect(await page.evaluate(() => "WebMCP" in window)).toBe(false);
  });
});
