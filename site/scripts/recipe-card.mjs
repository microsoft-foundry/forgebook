import sharp from "sharp";

const colors = {
  surface: "#ffffff",
  text: "#242424",
  secondaryText: "#616161",
  dot: "#2a2a44",
};
const escape = value => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");

// Same 2px dot on a 16px grid as public/images/og/forgebook.png, strongest toward the lower-left and right edges.
const dotField = Buffer.from(`<svg width="1200" height="630" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <pattern id="dots" x="7" y="1" width="16" height="16" patternUnits="userSpaceOnUse">
      <rect width="2" height="2" fill="${colors.dot}"/>
    </pattern>
    <radialGradient id="lowerLeft" cx="0" cy="630" r="760" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#fff" stop-opacity=".075"/><stop offset="1" stop-color="#fff" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="right" cx="1200" cy="300" r="640" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#fff" stop-opacity=".075"/><stop offset="1" stop-color="#fff" stop-opacity="0"/>
    </radialGradient>
    <mask id="fade">
      <rect width="1200" height="630" fill="#fff" fill-opacity=".03"/>
      <rect width="1200" height="630" fill="url(#lowerLeft)"/>
      <rect width="1200" height="630" fill="url(#right)"/>
    </mask>
  </defs>
  <rect width="1200" height="630" fill="url(#dots)" mask="url(#fade)"/>
</svg>`);

async function lettering(value, weight, size, color, width, tracking = 0) {
  const spacing = tracking ? ` letter_spacing="${Math.round(tracking * size * 1024)}"` : "";
  return sharp({ text: {
    text: `<span foreground="${color}"${spacing}>${escape(value)}</span>`,
    font: `Segoe UI ${weight} ${size}`, width, wrap: "word-char", rgba: true,
  } }).png().toBuffer();
}

async function measured(value, weight, sizes, color, width, maxHeight, tracking) {
  for (const size of sizes) {
    const input = await lettering(value, weight, size, color, width, tracking);
    const { height } = await sharp(input).metadata();
    if (height <= maxHeight || size === sizes.at(-1)) {
      const fitted = height <= maxHeight ? input
        : await sharp(input).resize({ width, height: maxHeight, fit: "inside" }).png().toBuffer();
      return { input: fitted, height: (await sharp(fitted).metadata()).height };
    }
  }
}

export async function recipeCard(recipe, authors, logoSource, photo) {
  const layers = [{ input: dotField, left: 0, top: 0 }];
  async function label(value, weight, size, color, left, top, width, height) {
    if (value) layers.push({ input: (await measured(value, weight, [size], color, width, height)).input, left, top });
  }
  const logo = logoSource.match(/<svg\b[^>]*class="logo-light"[^>]*>[\s\S]*?<\/svg>/)?.[0]
    ?.replace('class="logo-light"', "")
    .replace("width={size}", 'width="48"')
    .replace("height={size}", 'height="48"');
  if (!logo) throw new Error("Could not load Forgebook's light-mode logo from Logo.astro.");
  layers.push({ input: await sharp(Buffer.from(logo)).resize(52, 52).png().toBuffer(), left: 64, top: 48 });
  await label("Forgebook", "Bold", 24, colors.text, 132, 63, 850, 36);
  // Size the title to its copy, then center the title and description between the header and byline.
  const title = await measured(recipe.title, "Bold", [72, 64, 56, 48], colors.text, 1072, 230, -0.02);
  const description = recipe.description
    ? await measured(recipe.description, "Regular", [30, 28], colors.secondaryText, 1000, 84)
    : null;
  const gap = description ? 28 : 0;
  const blockHeight = title.height + gap + (description?.height ?? 0);
  const blockTop = Math.round(124 + (476 - 124 - blockHeight) / 2);
  layers.push({ input: title.input, left: 62, top: blockTop });
  if (description) layers.push({ input: description.input, left: 65, top: blockTop + title.height + gap });
  const mask = Buffer.from('<svg width="76" height="76"><circle cx="38" cy="38" r="38" fill="white"/></svg>');
  layers.push({ input: await sharp(photo).rotate().resize(76, 76, { fit: "cover" })
    .composite([{ input: mask, blend: "dest-in" }]).png().toBuffer(), left: 64, top: 501 });
  await label(authors[0].name, "Bold", 24, colors.text, 158, 503, 976, 34);
  const coauthors = authors.slice(1).map(a => a.name);
  const credit = [authors[0].title, ...(coauthors.length ? [`with ${coauthors.join(", ")}`] : [])].join(" · ");
  await label(credit, "Regular", 20, colors.secondaryText, 158, 538, 976, 38);
  return sharp({ create: { width: 1200, height: 630, channels: 3, background: "#ffffff" } })
    .composite(layers).png().toBuffer();
}
