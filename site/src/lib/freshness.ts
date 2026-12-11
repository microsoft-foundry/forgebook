// Freshness marks are computed at build time. The daily 06:00 UTC rebuild means a mark can outlive its window by up
// to a day.
export const WINDOW_DAYS = 30;

export type FreshnessStatus = "new" | "updated";
type Dated = { date?: string; updated?: string };

const AND = new Intl.ListFormat("en", { style: "long", type: "conjunction" });

function withinWindow(day: string | undefined, now: number) {
  const time = day ? Date.parse(day) : Number.NaN;
  return !Number.isNaN(time) && Math.floor((now - time) / 864e5) < WINDOW_DAYS;
}

// New: first published in the last 30 days. Updated: revision raised in the last 30 days. New wins when both apply.
export function freshnessStatus(recipe: Dated, now = Date.now()): FreshnessStatus | null {
  if (withinWindow(recipe.date, now)) return "new";
  if (withinWindow(recipe.updated, now)) return "updated";
  return null;
}

// Every card shows the date the catalog sorts by, and every date carries its verb. A New recipe already revised says
// "revised", so "new" and "updated" never share a name.
export function dateKind(recipe: Dated, status: FreshnessStatus | null) {
  if (status === "new" && recipe.updated) return "revised";
  return recipe.updated ? "updated" : "published";
}

export const listAuthors = (names: string[]) => AND.format(names);

// The card link's name is one string: title, status, dated phrase, then byline ("Title, new, published 2026-12-02. By
// Nick Brady."). List rows hide the byline, so the name is kept in two parts and rebuilt when the view changes.
export function cardName(recipe: Dated & { title: string }, status: FreshnessStatus | null, names: string[]) {
  const latest = recipe.updated ?? recipe.date;
  const dated = latest ? `, ${dateKind(recipe, status)} ${latest}` : "";
  return {
    base: `${recipe.title}${status === "new" ? ", new" : ""}${dated}.`,
    by: names.length ? ` By ${listAuthors(names)}.` : "",
  };
}

// The tooltips repeat the legend's words; Updated also names its date.
export function freshnessTooltip(status: FreshnessStatus, date = "") {
  return status === "new" ? "New in the last 30 days" : `Updated ${date}, in the last 30 days`;
}

export function initials(name: string) {
  const words = name.split(/[\s._-]+/).filter(Boolean);
  return ((words[0]?.[0] ?? "") + (words.length > 1 ? words[words.length - 1][0] : "")).toUpperCase() || "?";
}

/*
 * new_16_filled and history_16_regular from Fluent System Icons (https://github.com/microsoft/fluentui-system-icons),
 * Copyright (c) 2020 Microsoft Corporation, MIT License.
 */
export const NEW_ICON_PATH =
  "M3.75 11h4.5a.75.75 0 0 1 .1 1.5h-4.6a.75.75 0 0 1-.1-1.5zh4.5zm1.47-5.78a.75.75 0 0 1 .98-.07l.08.07 3.5 3.5a.75.75 0 0 1-.98 1.13l-.08-.07-3.5-3.5a.75.75 0 0 1 0-1.06M11.75 3c.38 0 .7.28.74.65l.01.1v4.5a.75.75 0 0 1-1.5.1v-4.6c0-.41.34-.75.75-.75";
export const UPDATED_ICON_PATH =
  "M8 3a5 5 0 1 1-4.98 5.46.5.5 0 0 0-1 .08 6 6 0 1 0 1.48-4.5V2.5a.5.5 0 1 0-1 0v3c0 .28.22.5.5.5h3a.5.5 0 1 0 0-1H4a5 5 0 0 1 4-2m0 2.5a.5.5 0 1 0-1 0v3c0 .28.22.5.5.5h2a.5.5 0 1 0 0-1H8z";
