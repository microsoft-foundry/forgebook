import { getCollection } from "astro:content";
import type { APIRoute } from "astro";
import { readFile } from "node:fs/promises";
import path from "node:path";
import sharp from "sharp";
import { SITE } from "@/config";

export async function getStaticPaths() {
  return (await getCollection("notebooks")).flatMap(({ data }) => data.featuredImage
    ? [{ params: { slug: data.slug }, props: { file: data.featuredImage.path } }]
    : []);
}

export const GET: APIRoute = async ({ props }) => {
  const source = await readFile(path.resolve("..", "notebooks", props.file));
  const png = await sharp(source)
    .rotate()
    .resize(SITE.socialImage.width, SITE.socialImage.height, { fit: "contain", background: "#fff" })
    .flatten({ background: "#fff" }).png().toBuffer();
  return new Response(new Uint8Array(png), { headers: { "Content-Type": "image/png" } });
};
