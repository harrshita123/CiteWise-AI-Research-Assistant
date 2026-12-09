import type { Project } from "./model";

/** A claim the evidence preflight could not tie to its approved source. A qualification for review, not a verdict. */
export type ScientificIssue = { id: string; claimId: string; claimHash: string; sectionId: string; sourceId?: string; text: string;
  rules: string[]; reviewPassages: { passage_id: string; source_id: string; locator: string; quote: string }[];
  status: "open" | "corrected" | "author_confirmed"; runId?: string; created?: string; closed?: string; note?: string };
export type CorrectionAudit = { id: string; date: string; key: string | null; runId?: string; sectionId: string; claimId: string;
  status: "applied" | "rejected" | "insufficient_evidence" | "no_supported_proposal" | "author_confirmed" | "evidence_check_failed";
  method?: "author_edit" | "model_proposal"; before: string; after: string | null; note?: string; citations?: CorrectionCitation[];
  rules?: string[]; sectionBefore?: string; sectionAfter?: string;
  verification?: { method?: string; status: string; independent_review?: boolean };
  evidenceRecheck?: { status: "passed" | "failed"; rules: string[] } };
export type CorrectionCitation = { source_id: string; passage_id: string; title: string; locator: string; quote: string };
type Attribution = { source: string; locator: string | null; methods: string[]; numbers: string[] };
export type CorrectionProposal = { kind: "claim_correction"; status: string; section: string; claim_id: string; before?: string; after?: string;
  previous?: string; rules?: string[]; citations?: CorrectionCitation[];
  verification?: { status: string; quote: string | null; deterministic_rules: string[] };
  attribution?: { before: Attribution; after: Attribution };
  overlap?: { similarity_before: number | null; similarity_after: number | null; open_issues_before: number; open_issues_after: number } | null;
  evidence_check?: { rules: string[]; review_passages: { passage_id: string; source_id: string; locator: string; quote: string }[] } };

/** Mirrors the server: an issue stays open while its claim is unchanged in the manuscript. The server decides the gate. */
export function openScientificIssues(project: Project): ScientificIssue[] {
  const issues = project.scientificReview?.issues ?? [];
  return issues.filter(issue => {
    if (issue.status !== "open") return false;
    const claim = project.claims.find(row => row.id === issue.claimId);
    const section = project.sections.find(row => row.id === issue.sectionId);
    return Boolean(claim && section && claim.text === issue.text && (!claim.hash || claim.hash === issue.claimHash)
      && section.body.includes(claim.text));
  });
}

const RULES: Record<string, string> = {
  missing_method_or_named_term: "the cited passage does not name the method or term the claim names",
  missing_finding: "no cited passage states this finding",
  conflicting_condition_value: "the value belongs to a different condition in the source",
  conflicting_experiment_evidence: "the source reports this for a different experiment",
  source_attribution_unresolved: "the claim's source passage could not be found",
  missing_number: "a number in the claim is not in the cited passage",
};
export const ruleText = (rule: string) => RULES[rule] ?? rule.replaceAll("_", " ");

const EXPLANATIONS: Record<string, string> = {
  missing_method_or_named_term: "The method in your manuscript does not match the method described in the cited source.",
  missing_finding: "None of the cited passages states this finding.",
  conflicting_condition_value: "This value belongs to a different condition in the source.",
  conflicting_experiment_evidence: "The source reports this result for a different experiment.",
  source_attribution_unresolved: "CiteWise could not find the passage this statement cites.",
  missing_number: "A number in your statement does not appear in the cited passage.",
};
/** A complete, plain sentence for the author: what is wrong with the statement. */
export const issueExplanation = (rule: string) => EXPLANATIONS[rule] ?? `This statement needs checking: ${ruleText(rule)}.`;

export const PROPOSAL_STATUS: Record<string, string> = {
  insufficient_evidence: "The approved sources contain no passage that supports a correction. Edit the claim yourself, remove it, or keep it after checking the source.",
  no_supported_proposal: "CiteWise could not write a correction that the verifier found fully supported, so nothing was proposed. Edit the claim yourself or keep it after checking the source.",
  already_attempted: "A correction was already tried for this claim with the same evidence. Edit the claim, approve more sources, or keep it after checking.",
  evidence_supports_claim: "The approved source now supports this claim as written. Keep it after checking, or edit it.",
  claim_changed: "The claim changed since the review. Check originality again to refresh the review.",
  not_eligible: "Only generated, verified statements can be corrected here. Edit this text in Write.",
  source_not_approved: "The claim's source is no longer approved for this project.",
};

const list = (values: string[]) => values.length ? values.join(", ") : "none";
/** Scientific attribution changes, reported apart from textual overlap. */
export function attributionChanges(proposal: CorrectionProposal) {
  const before = proposal.attribution?.before;
  const after = proposal.attribution?.after;
  if (!before || !after) return [];
  const rows: { label: string; before: string; after: string }[] = [];
  if (list(before.methods) !== list(after.methods)) rows.push({ label: "Methods named", before: list(before.methods), after: list(after.methods) });
  if (list(before.numbers) !== list(after.numbers)) rows.push({ label: "Values", before: list(before.numbers), after: list(after.numbers) });
  if ((before.locator ?? "") !== (after.locator ?? "")) rows.push({ label: "Source location", before: before.locator ?? "unknown", after: after.locator ?? "unknown" });
  return rows;
}

/** How a closed issue or audit entry was decided, worded so that an author's acknowledgement never reads as verification. */
export function auditLabel(row: CorrectionAudit) {
  if (row.status === "author_confirmed") return "Kept by the author after checking the source (author acknowledgement, not independent verification)";
  if (row.status === "evidence_check_failed") return "Author edit not applied: the cited passage does not support it";
  if (row.status === "applied") return row.method === "author_edit"
    ? "Author correction applied after the evidence rules passed (not an independent scientific review)"
    : "Model-proposed correction applied after author approval";
  return row.status.replaceAll("_", " ");
}
