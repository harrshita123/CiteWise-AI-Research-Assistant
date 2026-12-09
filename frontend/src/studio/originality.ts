// Pure helpers for the originality report and publication formatting views (no network, no model).

export type MatchSource = { kind: string; source_id: string; paper_id: string; title: string; doi: string; url: string;
  page: number | null; section?: string; section_id: string; excerpt: { before: string; matched: string; after: string } };
export type OriginalityMatch = { id: string; section_id: string; section_title: string; start: number; end: number; text: string;
  words: number; method: "exact" | "near_duplicate" | "semantic"; score: number; details: Record<string, number>;
  category: string; category_label: string; severity: "high" | "medium" | "low"; attributed: boolean; quoted: boolean;
  permitted: boolean; action: string; source: MatchSource; review: "open" | "resolved" | "dismissed"; review_reason: string };
export type SectionMetric = { section_id: string; title: string; eligible: boolean; words_words: number; raw_words: number;
  adjusted_words: number; exact_words: number; raw_similarity: number | null; adjusted_similarity: number | null;
  exact_similarity: number | null; semantic_indicators: number; repeated_content: number };
export type OriginalityReport = { id?: string; status: string; status_label: string; outdated?: boolean; created?: string;
  automatic_revision_enabled?: boolean;
  ai_correction_enabled?: boolean;
  rewrite_proposals_enabled?: boolean;
  /** Claims behind flagged passages that the deterministic evidence check recorded for scientific review. */
  scientific?: { recorded: number; open: number; version?: number; deferred?: boolean };
  attempt?: number; trigger?: string; run_id?: string | null; policy?: Record<string, unknown> & { label?: string; overall_threshold?: number;
    section_threshold?: number; max_revision_attempts?: number };
  metrics?: { eligible_words: number; matched_words_raw: number; matched_words_adjusted: number; matched_words_exact: number;
    raw_similarity: number | null; adjusted_similarity: number | null; exact_similarity: number | null; formula: string;
    eligible_definition: string; sections: SectionMetric[] } | null;
  matches?: OriginalityMatch[]; summary?: { matches: number; open_issues: number; high_severity: number; attributed_matches: number;
    permitted_matches: number; semantic_indicators: number; sections_over_threshold: string[]; overall_over_threshold: boolean };
  coverage?: { sources_total: number; full_text_sources: number; abstract_only_sources: number; unavailable_sources: number;
    coverage_ratio: number; scope: string; available: { title: string; basis: string }[]; abstract_only: { title: string }[];
    unavailable: { title: string; reason: string }[];
    external?: { enabled: boolean; discovered: number; accessible: number; compared: number; query_basis: string;
      unavailable: { title: string; reason: string }[]; compared_sources: { title: string; doi?: string | null }[]; error?: string } };
  affected_sections?: string[]; model_calls?: number; duration_ms?: number;
  /** Per-section status derived on the server from the stored report and the current manuscript. */
  section_review?: SectionReview[];
  next_action?: { code: "check" | "sources" | "review_section" | "recheck" | "format"; message: string; section_id?: string } };

export type SectionReviewStatus = "not_checked" | "recheck_required" | "needs_originality_review" | "needs_scientific_review"
  | "author_review_required" | "insufficient_evidence" | "eligible";
export type SectionReview = { section_id: string; title: string; status: SectionReviewStatus; label: string; reason: string;
  similarity: number | null; open_matches: number; blocking_matches: number; high_severity: number; scientific_issues: number;
  attributed_matches: number };

export const OPEN_STATES = new Set(["revision_required", "human_review_required"]);

/** "17 of 29 words (58.6%)": the measured numerator and denominator, never a bare score. */
export function similarityText(matched: number | undefined, total: number | undefined, percent: number | null | undefined) {
  if (!total) return "No eligible text";
  return `${percent ?? 0}% (${matched ?? 0} of ${total} words)`;
}

/** The headline figure, or why there is none. Insufficient coverage is never shown as 0%. */
export function headline(report: OriginalityReport | undefined) {
  if (!report || report.status === "not_checked") return { value: "Not checked", detail: "" };
  if (report.status === "insufficient_source_coverage") return { value: "Insufficient source coverage", detail: "No source text was available to compare." };
  if (report.status === "failed" || !report.metrics) return { value: "Check unavailable", detail: "" };
  return { value: `${report.metrics.adjusted_similarity ?? 0}%`, detail: similarityText(report.metrics.matched_words_adjusted,
    report.metrics.eligible_words, report.metrics.adjusted_similarity) };
}

export type Segment = { text: string; match?: OriginalityMatch };

/** Split a section body into plain and matched segments by the report's character offsets (overlaps merged). */
export function highlightSegments(body: string, matches: OriginalityMatch[]): Segment[] {
  const sorted = matches.filter(row => row.start >= 0 && row.end <= body.length && row.end > row.start)
    .sort((a, b) => a.start - b.start || b.end - a.end);
  const segments: Segment[] = [];
  let cursor = 0;
  for (const row of sorted) {
    if (row.end <= cursor) continue;
    const start = Math.max(row.start, cursor);
    if (start > cursor) segments.push({ text: body.slice(cursor, start) });
    segments.push({ text: body.slice(start, row.end), match: row });
    cursor = row.end;
  }
  if (cursor < body.length) segments.push({ text: body.slice(cursor) });
  return segments;
}

export function openMatches(report: OriginalityReport | undefined) {
  return (report?.matches ?? []).filter(row => row.review === "open" && !row.permitted);
}

export function matchesBySection(report: OriginalityReport | undefined) {
  const groups = new Map<string, OriginalityMatch[]>();
  for (const row of report?.matches ?? []) groups.set(row.section_id, [...(groups.get(row.section_id) ?? []), row]);
  return groups;
}

export const METHOD_LABELS: Record<string, string> = { exact: "Exact match", near_duplicate: "Near-duplicate", semantic: "Similar meaning (indicator)" };

/** Progress text for the orchestrator's originality stages, from the real run state. */
export function originalityStageLabel(role: string | undefined, attempt: number | null | undefined, action?: string | null) {
  if (role === "originality_check") return attempt ? `Rechecking revised manuscript (revision ${attempt})` : "Checking manuscript originality";
  if (role === "originality_literature") return "Returning to literature review";
  if (role === "originality_outline") return "Reassessing the outline";
  if (role === "publication_format") return "Applying the publication template";
  if (action === "originality") return "Revising a matched passage";
  return "";
}

export type TemplateProfile = { id: string; name: string; publisher: string; publication_type: string; version: string;
  source_url: string; secondary_url?: string; document_class: string; columns: number; page_size: string; citation_style: string;
  bibliography_style: string; formats: string[]; required: string[]; recommended: string[]; author_fields: string[];
  figure_rules: string; table_rules: string; keyword_label?: string };
export type ValidationIssue = { code: string; severity: "blocking" | "advisory"; message: string };
export type FormattingArtifact = { id: string; template: string; template_version: string; created: string; outdated: boolean;
  revision: { version: number; fingerprint: string }; has_pdf: boolean; model_calls: number; options?: { final?: boolean; allow_unverified?: boolean };
  measurements: { page_count?: number; columns_detected?: number | null; page_size_points?: number[] };
  validation: { status: string; label: string; blocking: number; advisory: number; issues: ValidationIssue[] } };
export type Author = { name: string; department: string; organization: string; city: string; country: string; email: string;
  orcid: string; corresponding: boolean };

export const emptyAuthor = (): Author => ({ name: "", department: "", organization: "", city: "", country: "", email: "", orcid: "", corresponding: false });

/** Author entries the backend will render: a name is required; nothing else is filled in. */
export function authorProblems(author: Author) {
  const problems: string[] = [];
  if (author.email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(author.email)) problems.push("Email is not valid");
  if (author.orcid && !/^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$/.test(author.orcid)) problems.push("ORCID must look like 0000-0000-0000-0000");
  return problems;
}

export const GATE_CHECKS: Record<string, string> = {
  completeness: "section completeness", supported_claims: "supported statements", numbers: "numbers and units",
  method_terms: "method and named terms", attribution: "source attribution", meaning: "meaning of findings",
};

export type GateResult = { section: string; accepted: boolean; failed: string[];
  checks: Record<string, { passed: boolean; [key: string]: number | boolean }> };
type EvidenceLocation = { passage_id: string; source_id: string; locator: string };
type EvidenceCheck = { claim_text?: string; review_passages?: (EvidenceLocation & { quote: string })[];
  experiment_locations?: string[]; claim_id: string; retrieval: string; rules: string[]; passages?: EvidenceLocation[];
  components?: { component: string; status: string; rules: string[]; passages: EvidenceLocation[] }[];
  conflicts?: { component: string; passage_id: string; locator: string }[] };
export type PassageResult = { section: string; target: string; accepted: boolean; reason: string;
  author_action?: "scientific_claim_review"; attribution_issues_resolved?: number; evidence_checks?: EvidenceCheck[];
  diagnostics?: { stage: string; rules: { claim_id?: string; rule_id: string }[] } };
export type AttemptSummary = { passages: PassageResult[]; attempt: number; status: string; adjusted: number | null; words: number | null; openIssues: number;
  gate: GateResult[]; restored: { section: string; failed: string[]; lost?: Record<string, string[]> }[]; stopped?: string | null };

/** One row per originality check of a run, from the run's own stage artifacts. */
export function attemptTimeline(artifacts: { role: string; data: Record<string, unknown> }[] | undefined): AttemptSummary[] {
  return (artifacts ?? []).filter(row => row.role === "originality_check" && row.data?.kind === "originality").map(row => {
    const data = row.data as Record<string, unknown>;
    return { passages: (data.passage_results as PassageResult[] | undefined) ?? [], attempt: Number(data.attempt ?? 0), status: String(data.status ?? ""), adjusted: (data.adjusted_similarity as number | null) ?? null,
      words: (data.eligible_words as number | null) ?? null, openIssues: Number(data.open_issues ?? 0),
      gate: (data.quality_gate as GateResult[] | undefined) ?? [], restored: (data.restored as AttemptSummary["restored"] | undefined) ?? [],
      stopped: (data.stopped as string | null | undefined) ?? null };
  });
}
