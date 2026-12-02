import { observedFetch } from "./telemetry";
import { localPdfs } from "../demo/pdfs";
type AcademicMetadata = {
  title?: string | null;
  authors?: string[] | null;
  abstract?: string | null;
  version?: string | null;
  year?: number | null;
  venue?: string | null;
  publisher?: string | null;
  doi?: string | null;
  arxiv_id?: string | null;
  pmid?: string | null;
  pmcid?: string | null;
};

export type Paper = {
  id: string;
  filename: string;
  status: "processing" | "ready" | "failed" | "not_research" | "needs_review";
  page_count: number;
  chunk_count: number;
  embedding_model: string;
  embedding_dimensions: number;
  created_at: string;
  error: string | null;
  publication_identity?: (AcademicMetadata & {
    status: string;
    demo_sample?: boolean;
    reason?: string;
    checked_at?: string;
    next_retry_at?: string;
    retry_after?: string;
    evidence?: { authors_matched?: string[] };
    source?: string;
    source_url?: string | null;
  }) | null;
};

export type PaperDetail = {
  extracted_metadata?: AcademicMetadata | null;
  paper: Paper;
  chunks: { chunk_index: number; page_number: number; text: string; content_hash: string; section?: string | null }[];
};

export type PaperSummary = {
  total: number;
  ready: number;
  processing: number;
  failed: number;
};

const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

async function request<T>(path: string, options?: RequestInit, correlationId?: string): Promise<T> {
  let response: Response;
  try {
    response = await observedFetch("papers", `${apiBaseUrl}/api/v1/papers${path}`, {
      ...options,
      credentials: "include",
    }, correlationId);
  } catch {
    throw new Error("The paper service is unavailable. Check your connection and try again.");
  }
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const message = typeof payload?.detail === "string" ? payload.detail : "The paper could not be loaded.";
    throw new Error(response.status === 401 ? "Your session has expired. Please sign in again." : message);
  }
  return payload as T;
}

export function listPapers(offset = 0, limit = 50, status?: Paper["status"], correlationId?: string) {
  const filter = status ? `&status=${status}` : "";
  return request<Paper[]>(`?limit=${limit}&offset=${offset}${filter}`, undefined, correlationId);
}

export function getPaperSummary() {
  return request<PaperSummary>("/summary");
}

export function getPaper(id: string, chunkOffset = 0, chunkLimit = 10, correlationId?: string) {
  return request<PaperDetail>(`/${encodeURIComponent(id)}?chunk_offset=${chunkOffset}&chunk_limit=${chunkLimit}`, undefined, correlationId);
}

export function getLibraryPaper(id: string, signal?: AbortSignal, correlationId?: string) {
  return request<PaperDetail>(`/${encodeURIComponent(id)}?include_chunks=false`, { signal }, correlationId);
}

export function paperFileUrl(id: string) {
  if (import.meta.env.MODE === "recording") return localPdfs[id]?.url ?? "/demo/source-preview-unavailable.html";
  return `${apiBaseUrl}/api/v1/papers/${encodeURIComponent(id)}/file`;
}

export function uploadPaper(file: File, correlationId?: string) {
  const form = new FormData();
  form.append("file", file);
  return request<PaperDetail>("", { method: "POST", body: form }, correlationId);
}

export function deletePaper(id: string) {
  return request<null>(`/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function retryPublicationVerification(id: string) {
  return request<{status: string}>(`/${encodeURIComponent(id)}/verification/retry`, { method: "POST" });
}

export type PaperStructure = {
  title: string | null; authors: string[]; venue: string | null;
  page_count: number; readable_pages: number; unreadable_pages: number[]; partial: boolean;
  sections: { id: string; name: string; page: number; kind: "heading" | "subheading" | "references";
    confidence: "clear" | "likely"; excerpt: string; words: number }[];
  diagnostics: { multi_column_pages: number; classifications: Record<string, number>; truncated: boolean };
};

export async function getPaperStructure(id: string, correlationId?: string) {
  const result = await request<PaperStructure>(`/${encodeURIComponent(id)}/structure`, undefined, correlationId);
  if (!result || !Array.isArray(result.sections) || !Array.isArray(result.unreadable_pages) || !result.diagnostics) {
    throw new Error("CiteWise couldn’t identify the PDF structure. Try again or continue with limited structure.");
  }
  return result;
}
