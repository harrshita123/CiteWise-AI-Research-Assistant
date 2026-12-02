/**
 * Keeping the editor in step with server-side manuscript jobs without page reloads.
 * Pure helpers so the rules are tested independently of React.
 */
import type { OrchestraRun } from "./orchestraApi";

export const TERMINAL = new Set(["completed", "failed", "cancelled", "awaiting_review"]);
export const isActive = (run?: OrchestraRun) => run?.status === "pending" || run?.status === "running";

/** Accept a polled run only when it is the run being followed and not older than what is shown. */
export function mergeRun(current: OrchestraRun | undefined, incoming: OrchestraRun): OrchestraRun {
  if (!current || current.id !== incoming.id) return current && isActive(current) ? current : incoming;
  // A terminal state never goes back to active unless the run was resumed (its status is then pending again with
  // the same or a later cursor); a response from before that is stale.
  if (TERMINAL.has(current.status) && !TERMINAL.has(incoming.status) &&
      (incoming.cursor < current.cursor ||
        (current.updated && incoming.updated && incoming.updated <= current.updated))) return current;
  if (incoming.cursor < current.cursor && incoming.status === current.status) return current;
  return incoming;
}

/** Adopt a saved project copy only when it is at least as new as the last one adopted. */
export function shouldAdopt(lastVersion: number, incomingVersion: number) {
  return incomingVersion >= lastVersion;
}

/** The run the editor should follow on load: the most recently updated manuscript or section job. */
export function latestWritingRun<T extends { task: string; updated?: string; created?: string }>(runs: T[]) {
  return runs.filter(run => run.task === "manuscript" || run.task === "section_action")
    .sort((a, b) => String(b.updated ?? b.created ?? "").localeCompare(String(a.updated ?? a.created ?? "")))[0];
}
