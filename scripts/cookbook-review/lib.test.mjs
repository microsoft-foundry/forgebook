import assert from "node:assert/strict";
import test from "node:test";
import {
  AXES,
  COMMENT_LIMIT,
  MARKER,
  SCHEMA,
  TOTAL_POINTS,
  extractJson,
  fallbackSlug,
  notebookChangeMap,
  renderComment,
  renderFailure,
  renderNotebook,
  sanitize,
  selectTargets,
  tierFor,
  validateReview,
} from "./lib.mjs";

const target = { path: "notebooks/demo.ipynb", slug: "demo" };
const ctx = { repo: "microsoft-foundry/forgebook", headSha: "a".repeat(40), runUrl: "https://example.test/run" };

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

test("validateReview rejects non-array assumptions so publish cannot crash on them", () => {
  for (const assumptions of [{}, "text", [1], [""]]) {
    assert.match(validateReview(review(undefined, { assumptions }), [target]).join("\n"), /assumptions must be an array of non-empty strings/);
  }
  const omitted = review();
  delete omitted.recipes[0].assumptions;
  assert.deepEqual(validateReview(omitted, [target]), []);
  assert.doesNotThrow(() => renderComment(omitted, [target], ctx));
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

test("renderComment cannot be forged or split by untrusted model and PR values", () => {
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
  const body = renderComment(hostile, [hostileTarget], ctx);
  assert.equal(body.split(MARKER).length, 2, "exactly one marker");
  assert.ok(body.startsWith(MARKER));
  assert.equal(body.match(/<!--/g).length, 2, "only the marker and head comments");
  assert.doesNotMatch(body, /@octocat/);
  for (const line of body.split("\n").filter((row) => /^\| (Thesis|<code>|warning) \|/.test(row) || row.startsWith("| <code>"))) {
    assert.equal(line.split("|").length, 5, line);
  }
});

test("renderComment encodes notebook paths in link destinations", () => {
  const path = "notebooks/a (b)<!--.ipynb";
  const body = renderComment(review(undefined, { notebook: path }), [{ ...target, path }], ctx);
  assert.match(body, /\/notebooks\/a%20%28b%29%3C%21--\.ipynb\)/);
  assert.match(body, /\[<code>notebooks\/a \(b\)&lt;!--\.ipynb<\/code>\]/);
});

test("renderComment leads with the marker and includes the full scorecard", () => {
  const body = renderComment(review(), [{ ...target, health: { checks: [{ name: "no_leading_h1", passed: true, severity: "required", evidence: "ok" }] } }], ctx);
  assert.ok(body.startsWith(MARKER));
  assert.match(body, new RegExp(`Assessed head: \`${ctx.headSha}\``));
  assert.match(body, /Verdict: Revise and resubmit, 76\/105/);
  for (const [axis, max] of AXES) assert.ok(body.includes(`| ${axis} |`) && body.includes(`/${max} |`), axis);
  assert.match(body, /\| <code>no&#95;leading&#95;h1<\/code> \| pass/);
});

function assertWellFormed(body) {
  assert.ok(body.startsWith(MARKER));
  assert.equal(body.split(MARKER).length, 2, "exactly one marker");
  assert.doesNotMatch(body, /&#?[0-9a-z]*$/m, "no entity is split at a line end");
  assert.doesNotMatch(body, /[\uD800-\uDBFF](?![\uDC00-\uDFFF])/, "no split surrogate pair");
  const lines = body.split("\n");
  lines.forEach((line, i) => {
    if (/^\|[-:|]+\|$/.test(line)) assert.match(lines[i - 1], /^\| (Axis|Check) \|/, "separator follows its header");
    if (/^\| (Axis|Check) \|/.test(line)) assert.match(lines[i + 1] ?? "", /^\|[-:|]+\|$/, "header has its separator");
    if (line.startsWith("| ")) assert.equal(line.split("|").length, 5, line);
  });
  assert.doesNotMatch(lines.at(-1), /^(#{1,6} |\| (Axis|Check) \||\|[-:|]+\|$)/, "does not end on a heading or bare table header");
}

function hugeReview(recipes = 3) {
  const big = (label) => `${label} ${"pipe | and <tag> @user 🎉 ".repeat(400)}`;
  const one = review(undefined, {
    verdict_reason: big("reason"),
    hypothesis: big("hypothesis"),
    assumptions: Array.from({ length: 8 }, (_, i) => big(`assumption ${i}`)),
    required_fixes: Array.from({ length: 15 }, (_, i) => ({ severity: "Required", location: big(`loc ${i}`), finding: big("finding"), impact: big("impact"), fix: big("fix") })),
    advisory: Array.from({ length: 15 }, (_, i) => ({ severity: "Nit", location: `Cell ${i}`, finding: big("advisory finding"), fix: big("advisory fix") })),
  }).recipes[0];
  one.scores.forEach((score) => (score.notes = big("notes")));
  const paths = Array.from({ length: recipes }, (_, i) => `notebooks/demo-${i}.ipynb`);
  return { review: { schema: SCHEMA, recipes: paths.map((notebook) => ({ ...one, notebook })) }, targets: paths.map((path) => ({ path, slug: "demo" })) };
}

test("renderComment leaves reports under the limit untouched", () => {
  const body = renderComment(review(), [target], ctx);
  assert.doesNotMatch(body, /shortened|cut here|omitted/);
  assert.match(body, /Stale text\./);
});

test("renderComment shortens oversized reports on logical boundaries with a notice", () => {
  const { review: huge, targets } = hugeReview();
  const body = renderComment(huge, targets, ctx);
  assert.ok(body.length <= COMMENT_LIMIT, String(body.length));
  assertWellFormed(body);
  assert.match(body, /> \[!WARNING\]\n> This report was shortened/);
  assert.match(body, /cookbook-review-response/);
  assert.equal(body.match(/\*\*Verdict: /g).length, 3, "every recipe keeps its verdict");
  assert.equal(body.match(/\| \*\*Total\*\* \|/g).length, 3, "every recipe keeps its scorecard");
  for (const [axis] of AXES) assert.equal(body.split(`| ${axis} |`).length, 4, axis);
  assert.match(body, /more (advisory notes|required fixes) omitted to fit the comment limit/);
  assert.doesNotMatch(body, /cut here/);
});

test("renderComment cuts at a whole line, never mid-structure, when shortening is not enough", () => {
  const { review: huge, targets } = hugeReview(1);
  for (const limit of [2500, 3000, 3500, 4000]) {
    const body = renderComment(huge, targets, ctx, limit);
    assert.ok(body.length <= limit, `${body.length} > ${limit}`);
    assertWellFormed(body.slice(0, body.lastIndexOf("\n\n_Report cut here")));
    assert.match(body, /> \[!WARNING\]/);
    assert.match(body, /_Report cut here to fit the comment limit\. See the \[workflow run\]\(https:\/\/example\.test\/run\) for the rest\._$/);
  }
});

test("sanitize shortens at a word boundary and never splits a surrogate pair", () => {
  assert.equal(sanitize("alpha beta gamma delta", 18), "alpha beta gamma…");
  assert.equal(sanitize(`${"x".repeat(8)}🎉🎉`, 9), `${"x".repeat(8)}…`);
});

test("renderFailure never includes a score", () => {
  const body = renderFailure("Model response failed validation.", ctx);
  assert.ok(body.startsWith(MARKER));
  assert.match(body, /No score was produced/);
  assert.doesNotMatch(body, /\/105/);
});
