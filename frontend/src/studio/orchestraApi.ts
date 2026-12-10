import { observedFetch } from "../services/telemetry";

export type OrchestraTask = "outline" | "literature" | "section" | "refine" | "verify" | "figure" | "manuscript" | "review_manuscript" | "matrix"
  | "verify_manuscript" | "assist" | "section_action" | "originality_revision" | "claim_correction" | "originality_rewrite" | "refine_text";
export type SectionAction = "regenerate" | "expand" | "improve" | "review" | "correct";
export type OrchestraVenue = "article" | "cvpr2025" | "iclr2025";
export type ExportVenue = OrchestraVenue | "ieee_conference" | "springer_lncs";
export type OrchestraMaterials = { notes: string; methodology: string; study_state: "proposal" | "completed" | "unspecified"; results: string; guidelines: string };
export type OrchestraFigure = { chart: "line" | "bar" | "scatter" | "distribution" | "conceptual"; title: string;
  caption: string; x: string; y: string; units: string; data_csv: string; concepts: string; assisted: boolean };
export type OrchestraEvidence = { id: string; alias: string; source_id: string; paper_id: string; identity: string; title: string;
  page: number | null; section: string | null; source_format: "pdf" | "xml"; version: string[]; text: string };
export type OrchestraClaim = { claim_id: string; text: string; status: string; passages: string[];
  support: { alias: string; quote: string }[]; opposition?: { alias: string; quote: string }[] };
export type OrchestraArtifact = { role: string; section: string | null; usage?: { model?: string; dispatch_count?: number;
  input_tokens?: number; output_tokens?: number; reasoning_tokens?: number };
  data: { kind: string; text?: string; missing?: string[]; written?: { status: string; sentences?: number };
    claim_count?: number; batch_count?: number; removed?: { sectionId: string; text: string; status: string }[]; claims?: OrchestraClaim[]; withheld?: OrchestraClaim[]; evidence?: OrchestraEvidence[];
    caption?: string; title?: string; source?: string; chart?: string; units?: string; row_count?: number;
    issues?: { section_title: string; excerpt: string; kind: string; suggestion: string }[];
    cells?: { column: string; quote: string; source_id: string; title: string; page: number | null; section: string | null; evidence_id: string }[];
    section_plan?: { title: string; purpose: string; points: string[]; evidence_ids: string[]; figures: string[]; missing: string[] }[] } };
export type OrchestraRun = { id: string; project_version: number; task: OrchestraTask; section_id?: string | null; action?: SectionAction | null; status: "pending" | "running" |
  "awaiting_review" | "completed" | "failed" | "cancelled"; stages: string[]; cursor: number; reason?: string | null;
  stage_sections?: (string | null)[];
  stage_retries?: boolean[];
  stage_actions?: (string | null)[];
  stage_attempts?: (number | null)[];
  decision?: "accepted" | "rejected"; expected_dispatches: number; dispatches: number; reserved_tokens: number;
  progress?: string; retry_at?: string | null; artifacts?: OrchestraArtifact[]; created?: string; updated?: string };
export type OrchestraCapabilities = { upstream: string; model_transport: boolean; model_status?: "ready" | "busy" | "unavailable"; pdf_export: boolean; model_provider?: string | null; model?: string | null };

const base = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "") + "/api/v1/studio/projects";
const projectPath = (id: string) => `/${encodeURIComponent(id)}/orchestra`;
const runPath = (id: string, run: string) => `${projectPath(id)}/runs/${encodeURIComponent(run)}`;

export type UnverifiedReference = { sourceId: string; paperId?: string | null; title: string; status: string };
/** Export stopped because cited sources have unverified publication metadata; the sources are named. */
export class UnverifiedReferencesError extends Error {
  constructor(readonly references: UnverifiedReference[]) {
    super("Some cited sources have unverified publication metadata.");
  }
}

async function fetchOrchestra(path: string, body?: object, signal?: AbortSignal) {
  const response = await observedFetch("studio", base + path, {
    credentials: "include", signal,
    ...(body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as {detail?: unknown} | null;
    const detail = problem?.detail as { code?: string; references?: UnverifiedReference[] } | undefined;
    if (detail?.code === "unverified_export_reference" && Array.isArray(detail.references)) {
      throw new UnverifiedReferencesError(detail.references);
    }
    throw new Error(typeof problem?.detail === "string" ? problem.detail.replaceAll("_", " ") : "CiteWise could not complete this request.");
  }
  return response;
}

async function json<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
  return (await fetchOrchestra(path, body, signal)).json() as Promise<T>;
}

export const orchestraCapabilities = (signal?: AbortSignal) => json<OrchestraCapabilities>("/orchestra/capabilities", undefined, signal);
export const orchestraRuns = (id: string, signal?: AbortSignal) => json<OrchestraRun[]>(`${projectPath(id)}/runs`, undefined, signal);
export const orchestraRun = (id: string, run: string, signal?: AbortSignal) => json<OrchestraRun>(runPath(id, run), undefined, signal);
export const startOrchestra = (id: string, body: { version: number; task: OrchestraTask; section_id?: string;
  instructions: string; venue: OrchestraVenue; figure?: OrchestraFigure; prepare_matrix?: boolean;
  length?: "concise" | "standard" | "detailed"; action?: SectionAction; refine?: object; replace?: boolean; excerpt?: string; claim_id?: string }) =>
  json<OrchestraRun>(`${projectPath(id)}/runs`, body);
export const performRunAction = (id: string, run: string, action: "cancel" | "retry" | "review", body: object = {}) =>
  json<OrchestraRun>(`${runPath(id, run)}/${action}`, body);
/** The author keeps a flagged claim after checking its source; the note is kept in the correction audit. */
export const decideScientificIssue = (id: string, issue: string, body: { version: number; decision: "author_confirmed"; note: string }) =>
  json<{ version: number }>(`/${encodeURIComponent(id)}/scientific-issues/${encodeURIComponent(issue)}`, body);
/** Exact passages of an approved source near the author's statement, with PDF pages (no model call). */
export type IssuePassage = { passage_id: string; source_id: string; paper_id: string; locator: string; page: number | null; quote: string; text: string };
/** A correction target: the claim behind an open scientific issue, or a cited statement behind a similarity match. */
export type CorrectionTarget = { kind: "scientific-issues" | "claims"; id: string };
const targetPath = (id: string, target: CorrectionTarget) => `/${encodeURIComponent(id)}/${target.kind}/${encodeURIComponent(target.id)}`;
export const lookupCorrectionEvidence = (id: string, target: CorrectionTarget, body: { source_id: string; text: string }) =>
  json<{ source_id: string; title: string; passages: IssuePassage[] }>(`${targetPath(id, target)}/evidence`, body);
/** The author's own corrected statement and citation: checked first (apply false), then applied after review. */
export type ManualCorrectionResult = { status: "ready" | "applied" | "evidence_check_failed"; version: number;
  rules?: string[]; citation?: { source_id: string; passage_id: string; locator: string; quote: string };
  preview?: { before: string; after: string; sectionBefore: string; sectionAfter: string;
    citations: { source_id: string; passage_id: string; locator: string; quote: string }[] };
  scientific?: { open: number }; originality?: { status: string; adjusted_similarity: number | null; open_issues: number } | null };
export const submitCorrection = (id: string, target: CorrectionTarget, body: { version: number; claim_hash: string; text: string;
  source_id: string; passage_id: string; apply: boolean }) =>
  json<ManualCorrectionResult>(`${targetPath(id, target)}/correction`, body);
/** Current publication status of each cited source from the Library (no model or provider call). */
export type ReferenceStatus = { paperId: string; status: string | null; reason_code: string | null; verified: boolean };
export const referenceStatus = (id: string, signal?: AbortSignal) =>
  json<{ references: Record<string, ReferenceStatus> }>(`${projectPath(id)}/reference-status`, undefined, signal);
export const orchestraFigureUrl = (id: string, run: string) => base + runPath(id, run) + "/figure";
export const orchestraExport = (id: string, body: {version: number; venue: ExportVenue;
  format: "archive" | "latex" | "bibtex" | "pdf" | "docx" | "markdown"; figures: string[]; disclosure: string;
  citation_style?: "numeric" | "none"; allow_unverified_draft?: boolean }) =>
  fetchOrchestra(`${projectPath(id)}/export`, body);
