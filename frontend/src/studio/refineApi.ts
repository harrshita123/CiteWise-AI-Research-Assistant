import { observedFetch } from "../services/telemetry";
import type { Project } from "./model";
import type { ProtectedItem, RefinementEntry, Suggestion } from "./refine";

const base = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "") + "/api/v1/studio/projects";

export type ProtectedProblem = { section_id: string; missing_protected: string[]; new_numbers: string[] };
/** The server refused an edit because protected research content would change. */
export class ProtectedContentError extends Error {
  constructor(message: string, readonly problems: ProtectedProblem[]) { super(message); }
}

async function post<T>(projectId: string, path: string, body: object): Promise<T> {
  const response = await observedFetch("studio", `${base}/${encodeURIComponent(projectId)}/refine/${path}`, {
    method: "POST", credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as { detail?: unknown } | null;
    const detail = problem?.detail as { code?: string; message?: string; problems?: ProtectedProblem[] } | string | undefined;
    if (detail && typeof detail === "object" && detail.code === "protected_content_changed") {
      throw new ProtectedContentError(detail.message ?? "Protected research content would change.", detail.problems ?? []);
    }
    throw new Error(typeof detail === "string" ? detail : "CiteWise could not complete this request. Your text is unchanged.");
  }
  return response.json() as Promise<T>;
}

export type Analysis = { protected: ProtectedItem[]; spans: { start: number; end: number; kind: string }[]; suggestions: Suggestion[] };
export const analyzeText = (projectId: string, text: string, frozen: string[]) =>
  post<Analysis>(projectId, "analyze", { text, frozen });

export type RefineChange = { section_id: string; start: number; end: number; original: string; text: string };
export type ApplyResult = { version: number; project: Project; refinements: RefinementEntry[]; statements_to_verify: number;
  statements_removed: string[]; originality_outdated: boolean };
export const applyRefinement = (projectId: string, body: { version: number; run_id?: string | null;
  source: "proposal" | "partial" | "manual" | "suggestions" | "synonym"; changes: RefineChange[]; frozen: string[];
  confirm_protected_changes?: boolean }) => post<ApplyResult>(projectId, "apply", body);

export const restoreSection = (projectId: string, body: { version: number; section_id: string }) =>
  post<{ version: number; project: Project }>(projectId, "restore", body);
