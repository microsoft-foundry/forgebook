const configuredBaseUrl =
  process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:4321/forgebook/";

export const basePath = new URL(configuredBaseUrl).pathname.replace(/\/+$/, "");

export function sitePath(path: string): string {
  const relativePath = path.replace(/^\/+/, "");
  return relativePath ? `${basePath}/${relativePath}` : `${basePath}/`;
}

export function publicSiteUrl(path: string): string {
  return new URL(sitePath(path), "https://microsoft-foundry.github.io").href;
}
