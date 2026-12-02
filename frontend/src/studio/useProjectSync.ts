import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import type { Project } from "./model";
import { deleteStudioProject, listStudioProjects, saveStudioProject, StudioApiError } from "./studioApi";
import { mergeProjects, type SyncLedger } from "./projectSync";

export function useProjectSync(ownerId: string, projects: Project[], setProjects: Dispatch<SetStateAction<Project[]>>) {
  const key = `citewise-studio-sync:v1:${ownerId}`;
  const [status, setStatus] = useState<"loading" | "ready" | "offline">("loading");
  const [pending, setPending] = useState(0);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const ledger = useRef<SyncLedger>({});
  const active = useRef(new Map<string, Promise<number>>());
  const conflicts = useRef(new Set<string>());
  const removing = useRef(new Set<string>());
  const failed = useRef(new Map<string, string>());
  const current = useRef(projects);
  const statusRef = useRef(status);
  current.current = projects;
  statusRef.current = status;

  const storeLedger = useCallback(() => {
    try { localStorage.setItem(key, JSON.stringify(ledger.current)); } catch { /* browser cache is optional */ }
  }, [key]);

  useEffect(() => {
    let subscribed = true;
    void listStudioProjects().then(account => {
      if (!subscribed) return;
      let previous: SyncLedger = {};
      try { previous = JSON.parse(localStorage.getItem(key) || "{}") ?? {}; } catch { /* recover from account */ }
      const merged = mergeProjects(current.current, account, previous);
      ledger.current = merged.ledger;
      conflicts.current = merged.conflicts;
      failed.current.clear();
      storeLedger();
      setProjects(merged.projects);
      setError(merged.conflicts.size ? "An account version conflicts with a browser copy. Both copies have been kept." : "");
      setStatus("ready");
    }).catch(() => {
      if (subscribed) setStatus("offline");
    });
    return () => { subscribed = false; };
  }, [key, retry, setProjects, storeLedger]);

  const syncProject = useCallback(async (project: Project): Promise<number> => {
    if (removing.current.has(project.id)) throw new Error("This project is being deleted.");
    if (statusRef.current !== "ready") throw new Error("Account storage is unavailable. Reconnect before requesting an evidence preview.");
    if (conflicts.current.has(project.id)) throw new Error("This project has a sync conflict. Save a separate copy before continuing.");
    const running = active.current.get(project.id);
    if (running) {
      await running;
      return syncProject(project);
    }
    const prior = ledger.current[project.id];
    if (prior?.updated === project.updated) return prior.version;
    if (prior && Date.parse(prior.updated) > Date.parse(project.updated)) {
      throw new Error("The draft changed while preparing the preview. Try again with the current version.");
    }
    setPending(value => value + 1);
    const write = saveStudioProject(project, prior?.version ?? 0).then(({ version }) => {
      failed.current.delete(project.id);
      if (!failed.current.size && !conflicts.current.size) setError("");
      ledger.current[project.id] = { version, updated: project.updated };
      storeLedger();
      return version;
    }).catch(failure => {
      if (failure instanceof StudioApiError && failure.status === 410) {
        delete ledger.current[project.id];
        storeLedger();
        setProjects(previous => previous.filter(item => item.id !== project.id));
        throw failure;
      }
      failed.current.set(project.id, project.updated);
      if (failure instanceof StudioApiError && failure.status === 409) conflicts.current.add(project.id);
      const message = failure instanceof StudioApiError ? failure.message : "Account sync failed. This browser copy has been kept.";
      setError(message);
      throw new Error(message);
    }).finally(() => {
      active.current.delete(project.id);
      setPending(value => value - 1);
    });
    active.current.set(project.id, write);
    return write;
  }, [setProjects, storeLedger]);

  useEffect(() => {
    if (status !== "ready") return;
    const timer = window.setTimeout(() => {
      for (const project of projects) {
        if (!removing.current.has(project.id) && !conflicts.current.has(project.id) && !active.current.has(project.id) && failed.current.get(project.id) !== project.updated && ledger.current[project.id]?.updated !== project.updated) {
          void syncProject(project).catch(() => undefined);
        }
      }
    }, 420);
    return () => window.clearTimeout(timer);
  }, [pending, projects, status, syncProject]);

  function retrySync() {
    if (pending) return;
    setError("");
    setStatus("loading");
    setRetry(value => value + 1);
  }

  async function deleteProject(id: string) {
    if (statusRef.current !== "ready") throw new Error("Reconnect account storage before deleting a project.");
    if (removing.current.has(id)) return;
    removing.current.add(id);
    setPending(value => value + 1);
    try {
      await active.current.get(id)?.catch(() => undefined);
      const result = await deleteStudioProject(id);
      if (!result.deleted) throw new Error("Could not delete the project.");
      delete ledger.current[id];
      failed.current.delete(id);
      conflicts.current.delete(id);
      storeLedger();
      setProjects(previous => previous.filter(item => item.id !== id));
      if (!failed.current.size && !conflicts.current.size) setError("");
    } finally {
      removing.current.delete(id);
      setPending(value => value - 1);
    }
  }

  /** Accept a copy written by the server (for example, sections saved while a manuscript is generated). */
  const adoptServerCopy = useCallback((project: Project, version: number) => {
    const updated = new Date(Math.max(Date.now(), Date.parse(current.current.find(item => item.id === project.id)?.updated ?? "") + 1 || 0)).toISOString();
    ledger.current[project.id] = { version, updated };
    storeLedger();
    conflicts.current.delete(project.id);
    setProjects(previous => previous.map(item => item.id === project.id ? { ...project, updated } : item));
  }, [setProjects, storeLedger]);

  return { status, error, pending, retrySync, syncProject, deleteProject, adoptServerCopy,
    isConflict: (id: string) => conflicts.current.has(id) };
}
