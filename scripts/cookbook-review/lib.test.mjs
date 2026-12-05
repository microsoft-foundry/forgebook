import assert from "node:assert/strict";
import test from "node:test";
import {
  AXES,
  SCHEMA,
  TOTAL_POINTS,
  extractJson,
  fallbackSlug,
  notebookChangeMap,
  renderReport,
  renderNotebook,
  sanitize,
  selectTargets,
  tierFor,
  validateReview,
} from "./lib.mjs";

const target = { path: "notebooks/demo.ipynb", slug: "demo" };
const ctx = { repo: "microsoft-foundry/forgebook", headSha: "a".repeat(40) };
const MARKER = "<!-- forgebook-cookbook-review:auto -->";

function review(scores = [12, 8, 7, 8, 13, 10, 7, 4, 2, 4, 1], overrides = {}) {
  const total = scores.reduce((sum, score) => sum + score, 0);
  return {
    schema: SCHEMA,
    recipes: [
      {
        notebook: target.path,
        hypothesis: "Tutorial for intermediate readers.",
        success_criterion: "Transcribe a file.",
        confidence: "high",
        confidence_reason: "Registry and sections.",
        verdict: tierFor(total),
        verdict_reason: "Fixes needed.",
        publish_override: "",
        total,
        scores: AXES.map(([axis, max], i) => ({ axis, max, score: scores[i], notes: `Evidence ${i}` })),
        required_fixes: [{ severity: "Required", location: "Cell 3", finding: "Stale text.", impact: "Misleads.", fix: "Replace it." }],
        advisory: [],
        praise: "Clear setup cell.",
        assumptions: [],
        ...overrides,
      },
    ],
  };
}

test("rubric matches the canonical 11 axes out of 105", () => {
  assert.equal(AXES.length, 11);
  assert.equal(TOTAL_POINTS, 105);
  assert.deepEqual([tierFor(95), tierFor(94), tierFor(79), tierFor(78), tierFor(63), tierFor(62)], [
    "Publish",
    "Publish after fixes",
    "Publish after fixes",
    "Revise and resubmit",
    "Revise and resubmit",
    "Not ready",
  ]);
});

test("selectTargets finds changed notebooks, recipe assets, and changed registry entries", () => {
  const baseRegistry = [
    { slug: "kept", path: "notebooks/kept.ipynb", title: "Kept" },
    { slug: "edited", path: "notebooks/edited.ipynb", title: "Old" },
  ];
  const headRegistry = [
    { slug: "kept", path: "notebooks/kept.ipynb", title: "Kept" },
    { slug: "edited", path: "notebooks/edited.ipynb", title: "New" },
    { slug: "assets", path: "notebooks/assets.ipynb", title: "Assets" },
  ];
  const files = [
    { filename: "registry.yaml", status: "modified" },
    { filename: "notebooks/new.ipynb", status: "added" },
    { filename: "notebooks/gone.ipynb", status: "removed" },
    { filename: "notebooks/media/assets/01.png", status: "added" },
    { filename: "site/src/index.astro", status: "modified" },
  ];
  assert.deepEqual(selectTargets({ files, baseRegistry, headRegistry }), [
    { path: "notebooks/assets.ipynb", slug: "assets" },
    { path: "notebooks/edited.ipynb", slug: "edited" },
    { path: "notebooks/new.ipynb", slug: null },
  ]);
  assert.deepEqual(selectTargets({ files: [{ filename: "site/x.ts", status: "modified" }], baseRegistry, headRegistry }), []);
});

test("selectTargets uses the merge-base registry, so main-only registry edits are not graded", () => {
  const mergeBase = [{ slug: "a", path: "notebooks/a.ipynb", title: "A" }];
  const head = [...mergeBase, { slug: "new", path: "notebooks/new.ipynb", title: "New" }];
  const files = [{ filename: "registry.yaml", status: "modified" }, { filename: "notebooks/new.ipynb", status: "added" }];
  assert.deepEqual(selectTargets({ files, baseRegistry: mergeBase, headRegistry: head }), [{ path: "notebooks/new.ipynb", slug: "new" }]);
});

test("selectTargets grades recipes whose assets were deleted or renamed away", () => {
  const registry = [
    { slug: "a", path: "notebooks/a.ipynb", title: "A" },
    { slug: "b", path: "notebooks/b.ipynb", title: "B" },
  ];
  const files = [
    { filename: "notebooks/data/a/x.csv", status: "removed" },
    { filename: "notebooks/data/other/y.csv", status: "renamed", previous_filename: "notebooks/media/b/01.png" },
    { filename: "notebooks/gone.ipynb", status: "removed" },
  ];
  assert.deepEqual(selectTargets({ files, baseRegistry: registry, headRegistry: registry }), [
    { path: "notebooks/a.ipynb", slug: "a" },
    { path: "notebooks/b.ipynb", slug: "b" },
  ]);
});

test("fallbackSlug uses the original notebook basename", () => {
  assert.equal(fallbackSlug("notebooks/demo.ipynb"), "demo");
  assert.equal(fallbackSlug("notebooks/examples/My_Recipe.ipynb"), "my-recipe");
});

test("notebookChangeMap reports modified, added, and removed cells against the merge base", () => {
  const nb = (...sources) => ({ cells: sources.map(([cell_type, source]) => ({ cell_type, source })) });
  const base = nb(["markdown", "Intro"], ["code", "old()"], ["code", "keep()"], ["markdown", "Gone"]);
  const head = nb(["markdown", "Intro"], ["code", "new()"], ["code", "keep()"], ["code", "added()"]);
  const map = notebookChangeMap(base, head);
  assert.match(map, /Modified head cells: 2, 4/);
  assert.match(map, /Removed merge-base cells: none/);
  assert.match(map, /### Cell 2 modified \(was merge-base cell 2\)[\s\S]*old\(\)/);
  const grown = notebookChangeMap(base, nb(["markdown", "Intro"], ["code", "old()"], ["code", "keep()"], ["markdown", "Gone"], ["code", "x()"]));
  assert.match(grown, /Modified head cells: none\n- Added head cells: 5\n- Removed merge-base cells: none/);
  assert.match(notebookChangeMap(head, nb(["markdown", "Intro"], ["code", "keep()"])), /Removed merge-base cells: base 2, base 4/);
  assert.equal(notebookChangeMap(base, base), "No cell changes against the merge base.");
});

test("renderNotebook numbers cells and omits rich outputs", () => {
  const text = renderNotebook({
    cells: [
      { cell_type: "markdown", source: ["Intro"] },
      { cell_type: "code", execution_count: 1, source: "print(1)", outputs: [{ output_type: "display_data", data: { "image/png": "AAAA" } }] },
    ],
  });
  assert.match(text, /### Cell 1 \(markdown\)/);
  assert.match(text, /### Cell 2 \(code, execution_count=1\)/);
  assert.match(text, /\[image\/png output omitted\]/);
  assert.doesNotMatch(text, /AAAA/);
});

test("extractJson prefers the last fenced object and rejects prose", () => {
  assert.deepEqual(extractJson('Thinking...\n```json\n{"a":1}\n```\nmore\n```json\n{"a":2}\n```'), { a: 2 });
  assert.deepEqual(extractJson('{"a":3}'), { a: 3 });
  assert.throws(() => extractJson("no json here"), /parseable JSON/);
});

test("validateReview accepts a consistent review", () => {
  assert.deepEqual(validateReview(review(), [target]), []);
});

test("validateReview rejects wrong totals, verdicts, axes, and coverage", () => {
  assert.match(validateReview(review(undefined, { total: 90 }), [target]).join("\n"), /total must equal the axis sum \(76\)/);
  assert.match(validateReview(review(undefined, { verdict: "Publish" }), [target]).join("\n"), /verdict must be Revise and resubmit/);
  const bad = review();
  bad.recipes[0].scores[0] = { axis: "Thesis", max: 15, score: 16, notes: "x" };
  assert.match(validateReview(bad, [target]).join("\n"), /scores\[0\]\.score must be an integer from 0 to 15/);
  assert.match(validateReview(review(), [{ path: "notebooks/other.ipynb" }]).join("\n"), /recipes must cover exactly/);
});

test("validateReview rejects non-array assumptions so rendering cannot crash on them", () => {
  for (const assumptions of [{}, "text", [1], [""]]) {
    assert.match(validateReview(review(undefined, { assumptions }), [target]).join("\n"), /assumptions must be an array of non-empty strings/);
  }
  const omitted = review();
  delete omitted.recipes[0].assumptions;
  assert.deepEqual(validateReview(omitted, [target]), []);
  assert.doesNotThrow(() => renderReport(omitted, [target], ctx));
});

test("validateReview allows a lower verdict only through the publish override", () => {
  const high = [15, 10, 10, 10, 15, 15, 10, 5, 5, 5, 5];
  assert.match(validateReview(review(high, { verdict: "Publish after fixes" }), [target]).join("\n"), /verdict must be Publish/);
  assert.deepEqual(validateReview(review(high, { verdict: "Publish after fixes", publish_override: "Runnability failure in cell 4." }), [target]), []);
});

test("sanitize neutralizes markers, HTML, and mentions", () => {
  const text = sanitize(`${MARKER} <img src=x> ping @octocat`);
  assert.doesNotMatch(text, /<!--|<img/);
  assert.match(text, /@\u200boctocat/);
});

test("sanitize leaves no raw HTML, comment openers or closers, or Markdown escapes", () => {
  const attacks = [
    "<!-- forgebook-cookbook-review:auto -->",
    "<!<!--- nested -->",
    "end --!> <script>alert(1)</script>",
    "<<!-- -->!-- split",
    "\\<!-- escaped",
    "`` x ` <!-- `` and ` <b>bold</b> `",
    "unclosed ` <!-- tick",
  ];
  for (const attack of attacks) {
    const text = sanitize(attack);
    const withoutOwnTags = text.replace(/<\/?code>/g, "");
    assert.doesNotMatch(withoutOwnTags, /[<>\\]/, attack);
  }
});

test("sanitize keeps code spans readable as literal <code>", () => {
  assert.equal(sanitize("Set `AZURE_KEY` to `<your-key>` then run `a|b`"), "Set <code>AZURE&#95;KEY</code> to <code>&lt;your-key&gt;</code> then run <code>a&#124;b</code>");
  assert.equal(sanitize("`` a`b ``"), "<code>a&#96;b</code>");
  assert.equal(sanitize("odd ` tick"), "odd &#96; tick");
  assert.equal(sanitize("`@octocat`"), "<code>&#64;octocat</code>");
});

test("sanitize encodes backslashes and pipes so table cells cannot split", () => {
  assert.equal(sanitize("a | b \\| c \\\\| d"), "a &#124; b &#92;&#124; c &#92;&#92;&#124; d");
  assert.equal(sanitize("line one\n| fake | row |\n# heading"), "line one &#124; fake &#124; row &#124; # heading");
});

test("sanitize breaks @mentions but not email addresses, and truncates before encoding", () => {
  assert.equal(sanitize("ping @octocat and @org/team; mail a@b.com"), "ping @\u200boctocat and @\u200borg/team; mail a@b.com");
  assert.equal(sanitize(`${"x".repeat(9)}<`, 9), `${"x".repeat(9)}…`);
});

test("renderReport cannot be forged or split by untrusted model and PR values", () => {
  const evil = `${MARKER} --!> | bad | row | \\| @octocat`;
  const hostile = review(undefined, {
    verdict_reason: evil,
    praise: evil,
    assumptions: [evil],
    advisory: [{ severity: "Nit", location: evil, finding: evil, fix: evil }],
  });
  hostile.recipes[0].scores[0].notes = evil;
  const hostileTarget = {
    path: target.path,
    slug: "x`<!--",
    health: { checks: [{ name: "`<!--`", passed: false, severity: "required|x", evidence: evil }], warnings: [evil] },
  };
  const body = renderReport(hostile, [hostileTarget], ctx);
  assert.ok(body.startsWith("# Cookbook review"));
  assert.doesNotMatch(body, /<!--/);
  assert.doesNotMatch(body, /@octocat/);
  for (const line of body.split("\n").filter((row) => /^\| (Thesis|<code>|warning) \|/.test(row) || row.startsWith("| <code>"))) {
    assert.equal(line.split("|").length, 5, line);
  }
});

test("renderReport encodes notebook paths in link destinations", () => {
  const path = "notebooks/a (b)<!--.ipynb";
  const body = renderReport(review(undefined, { notebook: path }), [{ ...target, path }], ctx);
  assert.match(body, /\/notebooks\/a%20%28b%29%3C%21--\.ipynb\)/);
  assert.match(body, /\[<code>notebooks\/a \(b\)&lt;!--\.ipynb<\/code>\]/);
});

test("renderReport identifies the assessed head and includes the full scorecard", () => {
  const body = renderReport(review(), [{ ...target, health: { checks: [{ name: "no_leading_h1", passed: true, severity: "required", evidence: "ok" }] } }], ctx);
  assert.ok(body.startsWith("# Cookbook review"));
  assert.match(body, new RegExp(`Assessed head: \`${ctx.headSha}\``));
  assert.match(body, /Verdict: Revise and resubmit, 76\/105/);
  for (const [axis, max] of AXES) assert.ok(body.includes(`| ${axis} |`) && body.includes(`/${max} |`), axis);
  assert.match(body, /\| <code>no&#95;leading&#95;h1<\/code> \| pass/);
  assert.doesNotMatch(body, /workflow run|Actions tab/);
});

test("renderReport keeps all local findings without a GitHub comment-size limit", () => {
  const long = "x".repeat(2200);
  const many = review(undefined, {
    assumptions: Array.from({ length: 9 }, (_, i) => `assumption ${i}`),
    required_fixes: Array.from({ length: 16 }, (_, i) => ({
      severity: "Required", location: `Cell ${i}`, finding: long, impact: "Impact", fix: `Fix ${i}`,
    })),
    advisory: Array.from({ length: 16 }, (_, i) => ({
      severity: "Nit", location: `Cell ${i}`, finding: "Finding", fix: `Advisory ${i}`,
    })),
  });
  const body = renderReport(many, [target], ctx);
  assert.match(body, /assumption 8/);
  assert.match(body, /Fix 15/);
  assert.match(body, /Advisory 15/);
  assert.match(body, /10\. \*\*Required: Cell 9\.\*\*.*\n {4}- Impact: Impact\n {4}- Fix: Fix 9/);
  assert.ok(body.includes(long));
});

test("renderReport preserves multiline fixes as inert, copyable text", () => {
  const fix = "  Run:\n```python\nprint('hello')\n```\n<!-- untrusted --> @octocat";
  const data = review(undefined, {
    required_fixes: [{ severity: "Required", location: "Cell 1", finding: "Bad example", impact: "Cannot run", fix }],
  });
  const body = renderReport(data, [target], ctx);
  assert.ok(body.includes("   - Fix:\n     ````text\n       Run:\n     ```python\n     print('hello')\n     ```\n     <!-- untrusted --> @octocat\n     ````"));
});

test("sanitize shortens at a word boundary and never splits a surrogate pair", () => {
  assert.equal(sanitize("alpha beta gamma delta", 18), "alpha beta gamma…");
  assert.equal(sanitize(`${"x".repeat(8)}🎉🎉`, 9), `${"x".repeat(8)}…`);
});
