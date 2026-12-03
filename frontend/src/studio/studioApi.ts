import { observedFetch } from "../services/telemetry";
import type { ReferenceTopics } from "./referenceDirections";
import type { Gap, Project, Source } from "./model";
import type { LiteratureReview } from "./reviewMatrix";

const api = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "") + "/api/v1/studio/projects";

export class StudioApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request<T>(path: string, method = "GET", body?: object, signal?: AbortSignal): Promise<T> {
  const response = await observedFetch("studio", api + path, {
    method, signal, credentials: "include", headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as { detail?: unknown } | null;
    if (typeof problem?.detail === "string" && /^(Local AI |Writing assistance |AI topic analysis |CiteWise could not )/.test(problem.detail)) {
      throw new StudioApiError(response.status, problem.detail);
    }
    const messages: Record<number, string> = {
      401: "Sign in again to use account storage.",
      404: "This Studio feature or project is unavailable.",
      410: "This project has been deleted.",
      409: "A newer account version exists. This browser copy has been kept.",
      422: "The Studio request was invalid or the project is too large.",
      502: "The writing assistant did not return a usable result. Your manuscript was kept.",
      503: "The writing assistant is unavailable right now. Your work is saved.",
    };
    throw new StudioApiError(response.status, messages[response.status] ?? "The Studio server could not complete the request.");
  }
  return response.json() as Promise<T>;
}

export type SavedProject = { project: Project; version: number };

export async function listStudioProjects(): Promise<SavedProject[]> {
  const projects = [];
  for (let offset = 0; ; offset += 25) {
    const page = await request<SavedProject[]>(`?limit=25&offset=${offset}`);
    projects.push(...page);
    if (page.length < 25) return projects;
  }
}

export function saveStudioProject(project: Project, version: number) {
  return request<{ version: number }>(`/${encodeURIComponent(project.id)}/save`, "POST", { project, version });
}

export function getStudioProject(id: string) {
  return request<SavedProject>(`/${encodeURIComponent(id)}`);
}

export type Understanding = {
  plan: Pick<Project, "domain" | "problem" | "objectives" | "researchQuestions" | "paperType" | "direction"> &
    { scope: string; keywords: string[] };
  model_dispatch_count: number;
};

export function understandTopic(id: string, version: number) {
  return request<Understanding>(`/${encodeURIComponent(id)}/understand`, "POST", { version });
}

export function deleteStudioProject(id: string) {
  return request<{ deleted: boolean }>(`/${encodeURIComponent(id)}`, "DELETE");
}

const topicRequests = new Map<string, Promise<ReferenceTopics>>();
export function loadReferenceTopics(projectId: string, paperId: string) {
  const key = `${projectId}:${paperId}`;
  const existing = topicRequests.get(key);
  if (existing) return existing;
  const pending = request<ReferenceTopics>(`/reference-topics/${encodeURIComponent(paperId)}`).finally(() => topicRequests.delete(key));
  topicRequests.set(key, pending);
  return pending;
}

export type AcquiredReference = {
  source_id: string;
  status: NonNullable<Source["fullTextStatus"]>;
  paper_id?: string;
  reason?: string | null;
};

export type EvidenceCoverage = { question: string; status: "covered" | "limited" | "missing";
  sources: { paperId: string; score: number; page?: number | null; section?: string | null }[] };
export type EvidenceRecovery = {
  indexed_before: number; indexed_after: number; target: number; met_target: boolean; version: number; approved: boolean;
  attempts: { title: string; doi?: string | null; status: string; reason?: string | null }[];
  sources: Source[]; coverage: EvidenceCoverage[];
};

export type VisualSuggestions = {
  tables: (import("./model").ManuscriptTable & { section?: string })[];
  /** nature: "conceptual" diagrams show organisation, not evidence; "records" diagrams count the project's own records. */
  figures: (import("./orchestraApi").OrchestraFigure & { id: string; section?: string; nature?: "conceptual" | "records" })[];
  matrix?: LiteratureReview;
  charts_note?: string;
};

export function getVisualSuggestions(id: string) {
  return request<VisualSuggestions>(`/${encodeURIComponent(id)}/visual-suggestions`);
}

export function recoverStudioEvidence(id: string, version: number, target: number, checkQuestionCoverage = false, sectionId?: string) {
  return request<EvidenceRecovery>(`/${encodeURIComponent(id)}/recover-evidence`, "POST", {
    version, target, auto_approve: false, check_question_coverage: checkQuestionCoverage,
    ...(sectionId && { section_id: sectionId, max_attempts: 6 }),
  });
}

export function acquireStudioReferences(id: string, version: number, sourceIds: string[]) {
  return request<{ sources: AcquiredReference[] }>(`/${encodeURIComponent(id)}/acquire`, "POST", {
    version, source_ids: sourceIds,
  });
}

export type ResearchPreparation = {
  plan: Partial<Pick<Project, "domain" | "problem" | "objectives" | "researchQuestions" | "direction" |
    "assumptions" | "unknowns" | "contribution" | "paperType">> | null;
  opportunities: Omit<Gap, "id">[];
  outline: string[];
  evidence: { id: string; sourceId: string; paperId: string; page: number | null; section?: string; text: string }[];
  origin: "indexed_evidence_only" | "no_indexed_evidence" | "ai_review_required";
  matrix?: LiteratureReview;
  model_error?: string;
};

export function prepareStudioResearch(id: string, version: number) {
  return request<ResearchPreparation>(`/${encodeURIComponent(id)}/prepare`, "POST", { version });
}


export type RecordingOptions = { topics: string[]; references: string[]; publications: import("../services/papersApi").Paper[];
  manuscripts: { topic: string; mode: Project["mode"]; referenceId?: string | null; sources: Source[] }[] };
export function getRecordingOptions(signal: AbortSignal) {
  return request<RecordingOptions>("/recording-options", "GET", undefined, signal);
}
