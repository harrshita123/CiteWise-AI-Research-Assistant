/**
 * Where each approved source stands before writing. The states are distinct and only move forward on recorded facts:
 * a full-text link is not retrieval, retrieval is not indexing, and a verified publication identity says the
 * document is the publication it claims to be — not that its findings are correct.
 */
import type { Paper } from "../services/papersApi";
import type { Project, Source } from "./model";

export const VERIFIED_IDENTITIES = new Set(["verified_published", "verified_preprint", "corroborated_metadata", "verified_fulltext"]);
const CHECKING = new Set(["pending", "checking"]);

export type IdentityState = "verified" | "checking" | "unverified" | "conflicting" | "not_started";
export type SourceReadiness = {
  source: Source;
  discovered: true;
  retrieved: boolean;
  indexed: boolean;
  identity: IdentityState;
  identityReason: string;
  /** Indexed full text whose publication identity is verified: usable for writing without blocking final export. */
  ready: boolean;
  nextStep: string;
};

export function sourceReadiness(project: Project, papers: Paper[], prepared = false): SourceReadiness[] {
  const byId = new Map(papers.map(paper => [paper.id, paper]));
  return project.candidates.filter(source => project.approved.includes(source.id)).map(source => {
    const paper = source.paperId ? byId.get(source.paperId) : undefined;
    const indexed = source.fullTextStatus === "evidence_indexed" || paper?.status === "ready";
    const retrieved = indexed || source.fullTextStatus === "full_text_retrieved" || Boolean(paper);
    const record = paper?.publication_identity;
    const status = record?.status ?? "";
    // An indexed source whose Library record has not reached this view yet is still being checked, not unstarted,
    // so the view keeps refreshing until its identity result arrives.
    const identity: IdentityState = !paper ? (indexed || source.paperId ? prepared ? "unverified" : "checking" : "not_started") : VERIFIED_IDENTITIES.has(status) ? "verified"
      : CHECKING.has(status) || !status ? "checking" : status === "conflicting" ? "conflicting" : "unverified";
    const identityReason = identity === "verified" ? "Publication details match an academic record."
      : identity === "checking" ? "Checking publication details…"
      : identity === "not_started" ? (retrieved ? "Waiting for the stored copy." : "Checked once the full text is retrieved.")
      : record?.reason || "Publication details could not be confirmed.";
    const nextStep = !retrieved ? (source.fullTextStatus === "full_text_unavailable" ? "Replace with an accessible source" : "Retrieve full text")
      : !indexed ? "Waiting for indexing"
      : identity === "checking" || identity === "not_started" ? "Wait for the check"
      : identity === "verified" ? "" : "Re-check or replace";
    return { source, discovered: true, retrieved, indexed, identity, identityReason, ready: indexed && identity === "verified", nextStep };
  });
}

export function readinessSummary(rows: SourceReadiness[], discovered: number) {
  return {
    discovered, approved: rows.length,
    retrieved: rows.filter(row => row.retrieved).length,
    indexed: rows.filter(row => row.indexed).length,
    verified: rows.filter(row => row.identity === "verified").length,
    checking: rows.filter(row => row.identity === "checking").length,
    ready: rows.filter(row => row.ready).length,
    attention: rows.filter(row => row.indexed && (row.identity === "unverified" || row.identity === "conflicting")),
  };
}

export function sourceReadinessText(summary: ReturnType<typeof readinessSummary>) {
  return `${summary.discovered} found · ${summary.approved} approved · ${summary.retrieved} full texts retrieved · ${summary.indexed} indexed · ${summary.verified} publications verified · ${summary.ready} ready for writing`;
}
