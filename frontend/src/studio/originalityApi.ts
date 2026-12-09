import { UnverifiedReferencesError, type UnverifiedReference } from "./orchestraApi";
import { observedFetch } from "../services/telemetry";
import type { FormattingArtifact, OriginalityReport, TemplateProfile } from "./originality";

const base = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "") + "/api/v1/studio/projects";
const project = (id: string) => `/${encodeURIComponent(id)}`;

async function request<T>(path: string, body?: object): Promise<T> {
  const response = await observedFetch("studio", base + path, {
    credentials: "include",
    ...(body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => null) as { detail?: unknown } | null;
    const detail = problem?.detail;
    if (detail && typeof detail === "object" && "code" in detail && detail.code === "unverified_export_reference"
      && "references" in detail && Array.isArray(detail.references)) {
      throw new UnverifiedReferencesError(detail.references as UnverifiedReference[]);
    }
    const message = typeof detail === "string" ? detail
      : detail && typeof detail === "object" && "message" in detail ? String((detail as { message: string }).message)
      : Array.isArray(detail) ? "Check the entered values." : "CiteWise could not complete this request.";
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export type ReportHistoryRow = { id: string; created: string; status: string; attempt: number; trigger: string;
  adjusted_similarity: number | null; raw_similarity: number | null; open_issues: number | null; run_id?: string | null };

export const originalityReport = (id: string) => request<OriginalityReport>(`${project(id)}/originality`);
export const originalityHistory = (id: string) => request<ReportHistoryRow[]>(`${project(id)}/originality/history`);
export const runOriginalityCheck = (id: string, version: number) => request<OriginalityReport>(`${project(id)}/originality`, { version });
export const decideMatch = (id: string, report: string, match: string, decision: "resolved" | "dismissed" | "open", reason = "") =>
  request<OriginalityReport>(`${project(id)}/originality/${encodeURIComponent(report)}/matches/${encodeURIComponent(match)}`, { decision, reason });

export const publicationTemplates = () => request<{ templates: TemplateProfile[]; pdf_preview: boolean; note: string }>("/publication-templates");
export const latestFormatting = (id: string, template?: string) =>
  request<{ artifact: FormattingArtifact | null; revision: { version: number; fingerprint: string } }>(
    `${project(id)}/format${template ? `?template=${encodeURIComponent(template)}` : ""}`);
export const formatManuscript = (id: string, body: { version: number; template: string; final?: boolean;
  allow_unverified_draft?: boolean; disclosure?: string; figures?: string[]; citation_style?: "numeric" | "none"; include_accepted_figures?: boolean }) => request<FormattingArtifact>(`${project(id)}/format`, body);
export const formattedPdfUrl = (id: string, artifact: string, download = false) =>
  `${base}${project(id)}/format/${encodeURIComponent(artifact)}/pdf${download ? "?download=1" : ""}`;

/** The latest report as a file written from the stored results. */
export async function downloadOriginalityReport(id: string, format: "md" | "pdf" = "md") {
  const response = await observedFetch("studio", `${base}${project(id)}/originality/report.${format}`, {
    credentials: "include", method: format === "pdf" ? "POST" : "GET",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : "The report could not be downloaded.");
  }
  const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? `plagiarism-report.${format}`;
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
