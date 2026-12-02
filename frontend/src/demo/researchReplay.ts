import type { AnswerSource, AskResult, Conversation, SavedMessage } from "../services/researchApi";
import { asset, topicKey } from "./localState";
import { researchCases, type ResearchCase } from "./researchFixtures";

const caseKey = (row: ResearchCase) => topicKey(row.question);
const missingFixture = "This question has no prepared answer in the demo. Choose a suggested question to inspect its saved evidence.";

export function preparedRecommendations(paperId: string, messages: SavedMessage[], replyId?: string) {
  const seen = new Set(messages.map(message => topicKey(message.question)));
  const cases = researchCases[paperId] ?? [];
  const previous = messages.find(message => message.id === replyId);
  const previousCase = cases.find(row => previous && caseKey(row) === topicKey(previous.question));
  const viable = cases.filter(row => row.suggested !== false && !seen.has(caseKey(row)) && (!row.followFrom || row.followFrom === previousCase?.id));
  // Keep the external-evidence route visible alongside contextual follow-ups.
  const external = viable.find(row => row.id === "disagreement") ?? viable.find(row => row.kind === "sample_external");
  const numerical = !messages.length ? viable.find(row => row.id === "simulation-count") : undefined;
  const ordered = [...viable.filter(row => row.followFrom), ...(numerical ? [numerical] : []), ...(external ? [external] : []),
    ...viable.filter(row => !row.followFrom && row !== external && row !== numerical)];
  return [...new Map(ordered.map(row => [caseKey(row), row])).values()].map(row => ({
    id: row.id, text: row.question, recommendation_type: row.kind, page_number: row.pdf?.page ?? null, chunk_index: null,
  }));
}

export async function preparedAnswer(paperId: string, question: string, previous: Conversation | undefined,
  replyId: string | undefined, allowExternal: boolean): Promise<Omit<SavedMessage, "id" | "question" | "created_at">> {
  const cases = researchCases[paperId] ?? [];
  const reply = replyId ? previous?.messages.find(message => message.id === replyId) : previous?.messages.at(-1);
  const row = cases.find(item => caseKey(item) === topicKey(question) && (!item.followFrom ||
    cases.some(parent => parent.id === item.followFrom && reply && caseKey(parent) === topicKey(reply.question))));
  if (!row) return { answer: missingFixture, sources: [], status: "insufficient_evidence", answer_state: "INSUFFICIENT_EVIDENCE",
    assessment: { level: "none", chunk_ids: [], missing_information: "No matching prepared question in this context." } };
  const sources: AnswerSource[] = [];
  if (row.pdf) {
    const { page, excerpt } = row.pdf;
    let saved;
    if (paperId === "neves-2022") {
      const chunks = await asset<{ page_number: number; text: string; chunk_index: number; content_hash: string }[]>("sample-chunks-v2.json");
      saved = chunks.find(chunk => chunk.page_number === page && chunk.text.includes(excerpt));
    }
    sources.push({ id: "p1", ...(saved ?? { content_hash: "", chunk_index: -1, page_number: page, text: excerpt }), highlight_text: excerpt });
  }
  const assessment: NonNullable<AskResult["assessment"]> = { level: row.missing ? sources.length ? "partial" : "none" : "sufficient",
    chunk_ids: sources.map(source => source.id), missing_information: row.missing ?? "" };
  const withExternal = allowExternal && Boolean(row.external?.length);
  const external_sources = withExternal ? row.external : [];
  const status = row.external?.length && !withExternal ? sources.length ? "partially_supported" : "insufficient_evidence"
    : row.status ?? "answered";
  const answer = row.external?.length && !withExternal
    ? (sources.length ? "The PDF contains related evidence [p1], but it does not fully answer this question. " : "") +
      "External research is disabled for this question."
    : row.answer;
  const claims = row.claims?.filter(claim => withExternal || claim.section === "pdf") ??
    (status === "answered" && (sources.length || external_sources?.length) ? [{
      section: withExternal ? "external" as const : "pdf" as const,
      status: "supported", text: answer, supporting: withExternal
        ? external_sources!.map(source => ({ source_id: source.id, quote: source.excerpt ?? "" }))
        : sources.map(source => ({ source_id: source.id, quote: source.highlight_text })),
    }] : []);
  return { answer, status, sources, external_sources, claims, assessment,
    verification_status: status === "answered" ? "verified" : "not_verified",
    answer_state: status === "answered" ? "VERIFIED" : status === "insufficient_evidence" ? "INSUFFICIENT_EVIDENCE" : "PARTIALLY_SUPPORTED" };
}
