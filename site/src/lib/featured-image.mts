import fs from "node:fs";
import path from "node:path";

export interface FeaturedImage { path: string; alt: string }

export function validateFeaturedImage(root: string, value: unknown): asserts value is FeaturedImage {
  if (!value || typeof value !== "object" || !("alt" in value) || typeof value.alt !== "string" ||
      !value.alt.trim() || !("path" in value) || typeof value.path !== "string") {
    throw new Error("featuredImage requires a path and descriptive alt text");
  }
  const src = value.path;
  if (!/^media\/(?:[^/\\:%?#\x00-\x1f]+\/)*[^/\\:%?#\x00-\x1f]+\.(?:png|jpe?g|webp|gif|svg)$/i.test(src) ||
      src.split("/").some(part => part === "." || part === "..")) {
    throw new Error("featuredImage.path must name a PNG, JPEG, WebP, GIF or SVG under notebooks/media/");
  }
  const media = path.join(fs.realpathSync(root), "notebooks", "media") + path.sep;
  const file = path.resolve(root, "notebooks", src);
  if (!fs.existsSync(file) || !fs.realpathSync(file).startsWith(media) || !fs.statSync(file).isFile()) {
    throw new Error(`featuredImage.path is not a file inside notebooks/media/: ${src}`);
  }
}
