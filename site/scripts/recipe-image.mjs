import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline/promises";
import { parseArgs } from "node:util";
import { JSDOM } from "jsdom";
import { parse, stringify } from "yaml";
import { recipeCard } from "./recipe-card.mjs";
import { validateFeaturedImage } from "../src/lib/featured-image.mts";
import { createServer } from "vite";

const site = fileURLToPath(new URL("../", import.meta.url));
const root = path.resolve(site, "..");
const { positionals: [slug], values } = parseArgs({
  allowPositionals: true,
  options: { choose: { type: "string" }, alt: { type: "string" }, photo: { type: "string" }, list: { type: "boolean" } },
});
if (!slug || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)) throw new Error("Usage: npm run recipe:image -- <slug> [--list | --choose N|card|default] [--alt text] [--photo file]");
const registry = parse(await fs.readFile(path.join(root, "registry.yaml"), "utf8"));
const recipe = registry.find(entry => entry.slug === slug);
if (!recipe) throw new Error(`Unknown recipe: ${slug}`);
const nb = JSON.parse(await fs.readFile(path.join(root, recipe.path), "utf8"));
// Use the same renderer as publication, including HTML images and notebook outputs.
const server = await createServer({ root: site, configFile: false, optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true }, appType: "custom" });
let images;
try {
  const { renderNotebook } = await server.ssrLoadModule("/src/lib/notebook.ts");
  const nodes = JSDOM.fragment(renderNotebook(nb, recipe.path, "")).querySelectorAll("img[src]");
  images = [...new Map([...nodes].map(node => [node.getAttribute("src"), node.getAttribute("alt") || ""])).entries()];
} finally {
  await server.close();
}
function localPath(src) {
  return src.startsWith("/notebook/media/") ? decodeURIComponent(src.slice("/notebook/".length)) : undefined;
}
console.log(`${recipe.title}\n  default. Site-wide Forgebook image\n  card. Generate a branded author card`);
images.forEach(([src, alt], i) => console.log(`  ${i + 1}. ${alt || "Recipe image"} — ${src.startsWith("data:") ? "embedded image" : localPath(src) ?? src}`));
if (!values.list && (values.choose || process.stdin.isTTY)) {
  const terminal = createInterface({ input: process.stdin, output: process.stdout });
  try {
  const choice = values.choose ?? (await terminal.question("Choose a number, card, or default [default]: ")).trim();
  if (!choice || choice === "default") {
    console.log("Omit featuredImage from this registry entry to use the default Forgebook image.");
  } else {
    let file, alt, bytes;
    if (choice === "card") {
      const profiles = parse(await fs.readFile(path.join(root, "authors.yaml"), "utf8"));
      const authors = recipe.authors.map(({ github }) => profiles[github]);
      let photo;
      if (values.photo) photo = await fs.readFile(values.photo);
      else {
        const url = new URL(authors[0].avatar || `https://github.com/${recipe.authors[0].github}.png?size=200`);
        if (url.protocol !== "https:" || !["github.com", "avatars.githubusercontent.com"].includes(url.hostname)) {
          throw new Error("For a custom avatar host, use --photo with an approved local author photo.");
        }
        const response = await fetch(url, { signal: AbortSignal.timeout(10000) });
        if (!response.ok) throw new Error(`Author photo unavailable (${response.status}); use --photo with a local author photo.`);
        photo = Buffer.from(await response.arrayBuffer());
      }
      const logoSource = await fs.readFile(path.join(site, "src/components/Logo.astro"), "utf8");
      bytes = await recipeCard(recipe, authors, logoSource, photo);
      file = `media/${slug}/author-card.png`;
      alt = `${recipe.title} — ${authors.map(a => a.name).join(", ")}, Forgebook`;
    } else {
      const selected = images[Number(choice) - 1];
      if (!/^[1-9]\d*$/.test(choice) || !selected) throw new Error("Select a listed recipe image, card, or default.");
      const [src, caption] = selected;
      alt = caption;
      file = localPath(src);
      if (!file) {
        const embedded = /^data:image\/(png|jpeg|webp|gif);base64,([\s\S]+)$/.exec(src);
        if (!embedded) throw new Error(`Import an approved local copy of this image into notebooks/media/${slug}/ and set featuredImage.path to it: ${src.slice(0, 180)}`);
        file = `media/${slug}/recipe-image-${choice}.${embedded[1]}`;
        bytes = Buffer.from(embedded[2], "base64");
      }
    }
    alt = values.alt ?? (alt || (process.stdin.isTTY ? await terminal.question("Describe the image: ") : ""));
    if (!alt.trim()) throw new Error("Supply descriptive alt text with --alt.");
    if (bytes) {
      const directory = path.join(root, "notebooks", "media", slug);
      await fs.mkdir(directory, { recursive: true });
      if (await fs.realpath(directory) !== path.join(await fs.realpath(root), "notebooks", "media", slug)) throw new Error("Refusing to write through a symlink.");
      await fs.writeFile(path.join(root, "notebooks", file), bytes, { flag: "wx" });
      console.log(`Review notebooks/${file} before committing. Existing files are never overwritten.`);
    }
    const featuredImage = { path: file, alt };
    validateFeaturedImage(root, featuredImage);
    console.log(`Add this to the ${slug} registry entry:\n${stringify({ featuredImage })}`);
  }
  } finally {
    terminal.close();
  }
}
