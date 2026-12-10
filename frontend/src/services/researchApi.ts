import { validRecommendationResponse } from "../utils/recommendations";
import { observedFetch } from "./telemetry";
export type RetrievedPassage = {
  chunk_index: number;
  page_number: number;
  text: string;
  content_hash: string;
  highlight_text?: string;
};

export type AnswerSource = RetrievedPassage & { id: string; highlight_text: string };
export type ExternalSource = { id: string; title: string; url: string; published_date: string | null; excerpt?: string | null;
  publisher?: string | null; author?: string | null; verified_publication_date?: string | null;
  source_type?: "scholarly" | "web" | null };
/** Plain label for an external source: a recognised publication or an ordinary web page. */
export const externalSourceKind = (source: ExternalSource) =>
  source.source_type === "scholarly" ? "Scholarly source" : source.source_type === "web" ? "Web page (not a recognised publication)" : null;
export type EvidenceReview = { level: "sufficient" | "partial" | "none"; chunk_ids: string[]; missing_information: string };
export type ClaimReview = { section: "pdf" | "external"; status: string; supporting: { source_id: string; quote: string }[];
  text?: string; explanation?: string; opposing?: { source_id: string; quote: string }[] };

export type AskResult = {
  paper_id: string;
  question?: string | null;
  request_id?: string | null;
  conversation_id: string | null;
  message_id: string | null;
  status: "answered" | "not_mentioned" | "partially_supported" | "insufficient_evidence" | "contradictory_evidence";
  answer: string | null;
  sources: AnswerSource[];
  external_sources?: ExternalSource[];
  assessment?: EvidenceReview | null;
  claims?: ClaimReview[];
  verification_status?: "verified" | "not_verified" | "unavailable";
  answer_state?: "VERIFIED" | "PARTIALLY_SUPPORTED" | "INSUFFICIENT_EVIDENCE" | "VERIFICATION_UNAVAILABLE" | null;
  retry_after_seconds?: number;
  search_trace?: { answer_cache_hit?: boolean };
};

export type SavedMessage = {
  id: string;
  question: string;
  status: AskResult["status"];
  answer: string | null;
  sources: AnswerSource[];
  external_sources?: ExternalSource[];
  assessment?: EvidenceReview | null;
  claims?: ClaimReview[];
  created_at: string;
  feedback?: AnswerFeedback | null;
  verification_status?: AskResult["verification_status"];
  answer_state?: AskResult["answer_state"];
  retry_after_seconds?: number;
  /** Shown in this session only: the answer was a saved verified answer, not newly generated. */
  reused?: boolean;
};

export type AnswerFeedback = {
  rating: "helpful" | "incorrect";
  reason: "wrong_page" | "unsupported_answer" | "other" | null;
};

export type RecommendedQuestion = {
  id: string;
  text: string;
  recommendation_type: "paper" | "methodology" | "findings" | "limitations" | string;
  page_number: number | null;
  chunk_index: number | null;
};

export type Conversation = {
  id: string;
  paper_id: string;
  paper_filename: string | null;
  title: string;
  pinned: boolean;
  saved: boolean;
  created_at: string;
  updated_at: string;
  messages: SavedMessage[];
};

const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");

export class ResearchApiError extends Error {
  constructor(message: string, public status: number, public retryAfterSeconds: number | null = null,
    public retrieved: { paperId: string; passages: RetrievedPassage[] } | null = null,
    public limitSource: string | null = null) {
    super(message);
  }
}

async function researchRequest<T>(path: string, options?: RequestInit, requestId?: string,
  onResponse?: (response: Response, payload: unknown) => void): Promise<T> {
  let response: Response;
  try {
    response = await observedFetch("research", `${apiBaseUrl}/api/v1/research${path}`, {
      credentials: "include",
      ...options,
    }, requestId);
  } catch {
    throw new Error("Research is unavailable. Check your connection and try again.");
  }
  const payload = await response.json().catch(() => null);
  onResponse?.(response, payload);
  if (!response.ok) {
    const body = payload?.detail;
    const hasProviderPassages = (response.status === 429 && ["upstream_capacity", "rate_limited"].includes(body?.code))
      || ([502, 503].includes(response.status) && body?.code === "provider_unavailable");
    const detail = typeof body === "string" ? body
      : (hasProviderPassages || response.status === 429) && typeof body?.message === "string"
        ? body.message : "Research could not finish.";
    const retrieved = hasProviderPassages && typeof body.paper_id === "string" && Array.isArray(body.passages)
      ? { paperId: body.paper_id, passages: body.passages as RetrievedPassage[] } : null;
    const retryHeader = Number(response.headers.get("Retry-After"));
    const retryAfter = response.status === 429 && Number.isFinite(retryHeader) && retryHeader > 0
      ? Math.ceil(retryHeader) : null;
    const limitSource = response.status === 429 && typeof body?.limit_source === "string" ? body.limit_source : null;
    throw new ResearchApiError(detail, response.status, retryAfter, retrieved, limitSource);
  }
  return payload as T;
}

function questionOptions(paperId: string, question: string): RequestInit {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paper_id: paperId, question }),
  };
}

export async function searchPaper(paperId: string, question: string): Promise<RetrievedPassage[]> {
  const result = await researchRequest<{ passages: RetrievedPassage[] }>("/search", questionOptions(paperId, question));
  return result.passages;
}

export function askPaper(paperId: string, question: string, conversationId?: string,
  requestId?: string, replyToMessageId?: string, allowExternal?: boolean): Promise<AskResult> {
  return researchRequest<AskResult>("/ask", {
    ...questionOptions(paperId, question),
    body: JSON.stringify({ paper_id: paperId, question, conversation_id: conversationId,
      request_id: requestId, reply_to_message_id: replyToMessageId, allow_external: allowExternal }),
  }, requestId);
}

/** One question across two to four papers; every statement stays attributed to its study. */
export type CompareResult = {
  question: string;
  status: string;
  answer: string | null;
  papers: { paper_id: string; label: string; document_name: string; passages: number; addressed: boolean }[];
  sources: { id: string; page_number: number; highlight_text: string; document_name?: string | null }[];
  claims: { text: string; status: string; reason_code?: string | null; supporting: { source_id: string; quote: string }[] }[];
  verification_status: string;
  model_calls: number;
  saved_at?: string | null;
};

export function comparePapers(paperIds: string[], question: string): Promise<CompareResult> {
  return researchRequest<CompareResult>("/compare", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paper_ids: paperIds, question }),
  });
}

export type RecommendationResult = {
  recommendations: RecommendedQuestion[];
  status: "ready" | "insufficient_evidence";
  evidence_source?: "index" | "original_pdf";
  requestId: string;
  operationId: string | null;
};

export class RecommendationRequestError extends Error {
  constructor(public requestId: string, public operationId: string | null, cause: unknown) {
    super(cause instanceof ResearchApiError || cause instanceof Error && cause.message === "Suggestions returned an unexpected response."
      ? cause.message : "Suggestions are temporarily unavailable.", { cause });
  }
}

async function requestRecommendations(path: string, requestId: string, body?: object, remote = false): Promise<RecommendationResult> {
  const start = performance.now();
  let operationId: string | null = null;
  console.info("[FRONTEND REQUEST] Recommendations started", { request_id: requestId });
  try {
    const payload = await researchRequest<RecommendationResult>(`${path}?local_only=${!remote}`,
    body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
    requestId, (response, value) => {
      operationId = response.headers.get("X-Recommendation-Operation-ID");
      const items = (value as Partial<RecommendationResult> | null)?.recommendations;
      console.info("[FRONTEND REQUEST] Recommendations response", {
        request_id: requestId, operation_id: operationId, status: response.status,
        duration_ms: Math.round(performance.now() - start), array: Array.isArray(items),
        count: Array.isArray(items) ? items.length : null,
      });
    });
    if (!validRecommendationResponse(payload)) throw new Error("Suggestions returned an unexpected response.");
    return { ...payload, status: payload.recommendations.length ? "ready" : "insufficient_evidence", requestId, operationId };
  } catch (error) {
    throw new RecommendationRequestError(requestId, operationId, error);
  }
}

export function starterQuestions(paperId: string, requestId: string, remote = false): Promise<RecommendationResult> {
  return requestRecommendations(`/papers/${encodeURIComponent(paperId)}/recommendations`, requestId, undefined, remote);
}

export function alternativeQuestions(paperId: string, question: string, conversationId: string, requestId: string,
  remote = false): Promise<RecommendationResult> {
  return requestRecommendations(`/papers/${encodeURIComponent(paperId)}/recommendations/alternatives`, requestId,
    { question, conversation_id: conversationId }, remote);
}

export function followUpQuestions(conversationId: string, messageId: string, requestId: string,
  remote = false): Promise<RecommendationResult> {
  return requestRecommendations(`/conversations/${encodeURIComponent(conversationId)}/recommendations`, requestId,
    { message_id: messageId }, remote);
}

export function listConversations(): Promise<Conversation[]> {
  return researchRequest<Conversation[]>("/conversations");
}

export function getConversation(id: string): Promise<Conversation> {
  return researchRequest<Conversation>(`/conversations/${encodeURIComponent(id)}`);
}

export function updateConversation(id: string, update: { title?: string; pinned?: boolean; saved?: boolean }): Promise<Conversation> {
  return researchRequest<Conversation>(`/conversations/${encodeURIComponent(id)}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(update),
  });
}

export function deleteConversation(id: string): Promise<void> {
  return researchRequest<void>(`/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function saveAnswerFeedback(conversationId: string, messageId: string, feedback: AnswerFeedback): Promise<AnswerFeedback> {
  return researchRequest<AnswerFeedback>(`/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(feedback),
  });
}

export function retryVerification(conversationId: string, messageId: string): Promise<SavedMessage> {
  return researchRequest<SavedMessage>(`/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}/verify`, { method: "POST" });
}

export type ModelStatus = "ready" | "busy" | "unavailable";

export async function answerGenerationAvailable(): Promise<{ available: boolean; retryAfterSeconds: number; privateDevice?: boolean; modelStatus: ModelStatus; ownRequest?: boolean }> {
  const result = await researchRequest<{ answer_generation: boolean; retry_after_seconds: number; private_device_inference?: boolean; model_status?: ModelStatus; busy_with_own_request?: boolean }>("/capabilities");
  return { available: result.answer_generation, retryAfterSeconds: result.retry_after_seconds,
    privateDevice: result.private_device_inference, ownRequest: Boolean(result.busy_with_own_request),
    modelStatus: result.model_status ?? (result.answer_generation ? "ready" : "unavailable") };
}
