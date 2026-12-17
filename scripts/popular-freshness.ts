const MAX_POPULAR_AGE_MS = 48 * 60 * 60 * 1000;

export function assertPopularDataFresh(updatedAt: unknown, now = Date.now()): void {
  if (typeof updatedAt !== "string") {
    throw new Error("popular.json is missing a valid updatedAt timestamp.");
  }

  const updatedAtMs = Date.parse(updatedAt);
  if (!Number.isFinite(updatedAtMs)) {
    throw new Error("popular.json is missing a valid updatedAt timestamp.");
  }

  if (updatedAtMs > now) {
    throw new Error(`popular.json updatedAt is in the future: ${updatedAt}`);
  }

  const ageMs = now - updatedAtMs;
  if (ageMs > MAX_POPULAR_AGE_MS) {
    const ageHours = (ageMs / (60 * 60 * 1000)).toFixed(1);
    throw new Error(
      `popular.json was last refreshed ${ageHours} hours ago; the maximum permitted age is 48 hours.`
    );
  }
}
