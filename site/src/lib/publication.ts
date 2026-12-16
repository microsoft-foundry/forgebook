import { execFileSync } from "node:child_process";
import { parse } from "yaml";

const launch = "2026-06-02";
type Publication = { date: string; revision: number; updated?: string };
type Entry = { slug: string; date?: string; revision?: number };

export function revisionOf(entry: Entry) {
  const revision = entry.revision === undefined ? 1 : entry.revision;
  if (!Number.isSafeInteger(revision) || revision < 1) {
    throw new Error(`${entry.slug}: revision must be a positive integer`);
  }
  return revision;
}

export function recipePublication(entry: Entry, published: Publication | undefined, isPrPreview: boolean) {
  const revision = revisionOf(entry);
  if (revision < (published?.revision ?? 1)) {
    throw new Error(`${entry.slug}: do not remove or decrease a published revision`);
  }
  return {
    date: entry.date ?? published?.date,
    updated: published?.updated,
    inPr: isPrPreview && (!published || revision > published.revision),
  };
}

export function recordSnapshot(history: Map<string, Publication>, entries: Entry[], day: string) {
  for (const entry of entries) {
    const revision = revisionOf(entry);
    const prior = history.get(entry.slug);
    if (!prior) {
      history.set(entry.slug, { date: day < launch ? launch : day, revision });
    } else if (revision > prior.revision) {
      history.set(entry.slug, { ...prior, revision, updated: day < launch ? launch : day });
    }
  }
}

export function publicationHistory(root: string) {
  const git = (...args: string[]) => execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
  if (git("rev-parse", "--is-shallow-repository") === "true") {
    throw new Error("Full main history is required for publication dates. Fetch with git fetch --unshallow origin.");
  }
  // Preview uses its pinned base SHA, never a draft or synthetic PR merge commit.
  const ref = process.env.FORGEBOOK_PUBLICATION_REF || "refs/remotes/origin/main";
  const commits = git("log", "--first-parent", "--reverse", "--format=%H %ct", "--end-of-options", ref, "--", "registry.yaml");
  const history = new Map<string, Publication>();
  for (const row of commits.split("\n").filter(Boolean)) {
    const [sha, timestamp] = row.trim().split(" ");
    const entries: Entry[] = parse(git("show", `${sha}:registry.yaml`));
    recordSnapshot(history, entries, new Date(Number(timestamp) * 1000).toISOString().slice(0, 10));
  }
  return history;
}
