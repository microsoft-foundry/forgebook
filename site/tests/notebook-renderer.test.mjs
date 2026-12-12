import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createServer } from "vite";

const rendererPath = fileURLToPath(new URL("../src/lib/notebook.ts", import.meta.url));
let server;
let renderNotebook;

before(async () => {
  server = await createServer({
    configFile: false,
    appType: "custom",
    server: { middlewareMode: true },
  });
  ({ renderNotebook } = await server.ssrLoadModule(rendererPath));
});

after(async () => {
  await server?.close();
});

function render(markdown) {
  return renderNotebook(
    {
      cells: [{ cell_type: "markdown", metadata: {}, source: markdown }],
      metadata: {},
      nbformat: 4,
      nbformat_minor: 5,
    },
    "notebooks/example.ipynb",
    "/forgebook/preview/pr-123",
  );
}

test("preserves HTTPS video embeds only for exact trusted hosts and embed paths", () => {
  const html = render(
    '<iframe src="https://www.youtube.com/embed/video-id?controls=0" title="Demo"></iframe>',
  );

  assert.match(html, /src="https:\/\/www\.youtube\.com\/embed\/video-id\?controls=0"/);
  assert.match(html, /title="Demo"/);
  assert.match(html, /loading="lazy"/);
});

test("rejects lookalike domains, non-HTTPS URLs, and non-embed pages", () => {
  const html = render([
    '<iframe src="https://youtube.com.attacker.invalid/embed/video"></iframe>',
    '<iframe src="http://www.youtube.com/embed/video"></iframe>',
    '<iframe src="https://www.youtube.com/watch?v=video"></iframe>',
  ].join("\n"));

  assert.doesNotMatch(html, /youtube\.com/);
});

test("rebuilds trusted iframes without restoring attacker-controlled attributes", () => {
  const html = render(
    '<iframe src="https://www.youtube.com/embed/video-id" onload="alert(1)" srcdoc="<script>alert(2)</script>" allow="camera *"></iframe>',
  );

  assert.match(html, /allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"/);
  assert.match(html, /allowfullscreen/);
  assert.doesNotMatch(html, /onload|srcdoc|camera \*/i);
});

test("parses iframe elements without creating tags from removed markup", () => {
  const html = render(
    '<if<iframe src="https://evil.example/"></iframe>rame src="https://evil.example/" onload="alert(1)"></iframe>',
  );

  const fragment = JSDOM.fragment(html);
  assert.equal(fragment.querySelectorAll("iframe").length, 0);
  assert.equal(fragment.querySelector("[onload]"), null);
});

test("keeps iframe examples in code blocks as text", () => {
  const html = render('```html\n<iframe src="https://www.youtube.com/embed/example"></iframe>\n```');
  const fragment = JSDOM.fragment(html);

  assert.equal(fragment.querySelectorAll("iframe").length, 0);
  assert.match(fragment.querySelector("code").textContent, /<iframe src=/);
});

test("keeps shell variables in code literal while rendering math outside code", () => {
  const html = render([
    "Set `$HOME` and `$PATH`, then solve $x^2$:",
    "",
    "```bash",
    'MAI_ENDPOINT="$(az cognitiveservices account show --resource-group "$RESOURCE_GROUP" -o tsv)"',
    "```",
  ].join("\n"));
  const fragment = JSDOM.fragment(html);
  const code = [...fragment.querySelectorAll("code")].map((element) => element.textContent);

  assert.deepEqual(code.slice(0, 2), ["$HOME", "$PATH"]);
  assert.equal(code[2].trim(), 'MAI_ENDPOINT="$(az cognitiveservices account show --resource-group "$RESOURCE_GROUP" -o tsv)"');
  assert.equal(fragment.querySelectorAll("code .katex").length, 0);
  assert.equal(fragment.querySelectorAll("p .katex").length, 1);
});

test("preserves distinct trusted iframes across markdown cells", () => {
  const html = renderNotebook(
    {
      cells: [
        { cell_type: "markdown", metadata: {}, source: '<iframe src="https://www.youtube.com/embed/first"></iframe>' },
        { cell_type: "markdown", metadata: {}, source: '<iframe src="https://player.vimeo.com/video/123"></iframe>' },
      ],
      metadata: {},
      nbformat: 4,
      nbformat_minor: 5,
    },
    "notebooks/example.ipynb",
    "/forgebook",
  );
  const sources = [...JSDOM.fragment(html).querySelectorAll("iframe")].map((frame) => frame.getAttribute("src"));
  assert.deepEqual(sources, ["https://www.youtube.com/embed/first", "https://player.vimeo.com/video/123"]);
});

test("rewrites relative assets under the configured preview base path", () => {
  const html = render('<img src="media/diagram.png">');

  assert.match(html, /src="\/forgebook\/preview\/pr-123\/notebook\/media\/diagram\.png"/);
});

test("sanitizes executable attributes from ordinary notebook HTML", () => {
  const html = render('<img src="x" onerror="alert(1)"><script>alert(2)</script>');

  assert.doesNotMatch(html, /onerror|<script/i);
});

test("wraps each table in a scroll container named by its caption or column headers", () => {
  const html = render([
    "| Symptom | Likely cause | Fix |",
    "| --- | --- | --- |",
    "| 401 | Wrong key | Copy the key |",
    "",
    "<table><caption>Supported regions</caption><tr><th>Region</th></tr></table>",
    "",
    '<table><thead><tr><th></th><th>field_name</th><th>confidence</th></tr></thead><tbody><tr><td>0</td><td>total</td><td>0.86</td></tr></tbody></table>',
  ].join("\n"));

  const wrappers = [...JSDOM.fragment(html).querySelectorAll(".notebook-table")];
  assert.deepEqual(wrappers.map((wrapper) => wrapper.firstElementChild?.tagName), ["TABLE", "TABLE", "TABLE"]);
  assert.deepEqual(wrappers.map((wrapper) => wrapper.getAttribute("data-scroll-label")), [
    "Table: Symptom, Likely cause, Fix",
    "Supported regions",
    "Table: field_name, confidence",
  ]);
  // Focusability and the region role are applied in the browser only while a table overflows.
  assert.ok(wrappers.every((wrapper) => !wrapper.hasAttribute("tabindex") && !wrapper.hasAttribute("role")));
});
