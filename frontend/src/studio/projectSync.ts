import type { Project } from "./model";
import type { SavedProject } from "./studioApi";

type Version = { version: number; updated: string };
export type SyncLedger = Record<string, Version>;

export function mergeProjects(local: Project[], account: SavedProject[], ledger: SyncLedger) {
  const remote = new Map(account.map(item => [item.project.id, item]));
  const nextLedger: SyncLedger = {};
  const conflicts = new Set<string>();
  const projects = local.map(project => {
    const saved = remote.get(project.id);
    if (!saved) return project;
    remote.delete(project.id);
    const known = ledger[project.id];
    if (JSON.stringify(saved.project) === JSON.stringify(project) || known?.updated === project.updated) {
      nextLedger[project.id] = { version: saved.version, updated: saved.project.updated };
      return saved.project;
    }
    if (known?.version === saved.version) {
      nextLedger[project.id] = known;
    } else {
      conflicts.add(project.id);
    }
    return project;
  });
  for (const saved of remote.values()) {
    nextLedger[saved.project.id] = { version: saved.version, updated: saved.project.updated };
    projects.push(saved.project);
  }
  return { projects, ledger: nextLedger, conflicts };
}
