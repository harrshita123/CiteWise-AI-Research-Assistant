/**
 * Section Confidence Engine.
 *
 * Every number here is counted from records the final claim verification already saved (claim statuses,
 * supporting passages, per-section generation tallies, reference metadata). Nothing is estimated by a model,
 * and no extra model request is made. Evidence coverage is a count ratio, not a statistical confidence
 * interval and not a guarantee that a statement is correct.
 */
import type { Claim, Project, Section } from "./model";

/** Display thresholds for evidence coverage. These are UI heuristics for colour and wording only. */
export const coverageThresholds = { strong: 85, moderate: 60 } as const;

const ASSESSED = new Set(["Supported", "Partially supported", "Unsupported", "Conflicting"]);
/** Sections that hold no factual claims of their own: keywords, search description, references, author results. */
const NOT_APPLICABLE_STATES = new Set(["deterministic", "references", "author_supplied"]);

export const REVIEW_KINDS: Record<string, string> = {
  off_purpose: "Does not fit this section", repetition: "Repeats another section", unsupported_causality: "States a cause the evidence does not",
  hypothesis_as_finding: "States a hypothesis as a finding", simulated_as_observed: "Presents simulated results as observed",
  misattribution: "May attribute work to the wrong source", summary_mismatch: "Says something the body does not",
};

export type ConfidenceTone = "strong" | "moderate" | "weak" | "pending" | "neutral" | "empty";
export type SectionConfidence = {
  sectionId: string;
  /** "assessed": coverage is available; "pending": factual claims await final verification; "author": text without
   *  generated claims; "not_applicable": no factual claims expected; "empty": no text. */
  kind: "assessed" | "pending" | "needs_evidence" | "author" | "not_applicable" | "empty";
  /** Compact text beside the heading: a percentage only when statements were actually assessed. */
  badge: string;
  /** Some factual statements (or author additions) are not yet assessed, so the percentage covers only part of the text. */
  partiallyAssessed: boolean;
  /** Original generation counts are missing (drafts made before counts were recorded). */
  legacy: boolean;
  issues: { kind: string; excerpt: string; suggestion: string }[];
  coverage: number | null;
  /** Fully supported retained statements as a share of every statement the writer drafted for the section. */
  generationSupportRate: number | null;
  counts: { total: number; supported: number; partial: number; unsupported: number; contradicted: number;
    unchecked: number; corrected: number; removed: number; rejected: number; drafted: number; changed: number;
    /** Sentences no recorded claim covers (author additions or rewrites): not assessed until "Review statements". */
    unassessed: number };
  sources: string[];
  numeric: { total: number; supported: number };
  complete: boolean;
  missing: string[];
  relevance: { status: "ok" | "attention" | "unknown"; notes: string[]; failed?: boolean };
  identity: { verified: number; unverified: number; unknown: number };
  label: string;
  tone: ConfidenceTone;
  needsAttention: boolean;
};

function liveClaims(project: Project, section: Section) {
  return project.claims.filter(claim => claim.sectionId === section.id && claim.text && section.body.includes(claim.text));
}

/** Sentences in a section that no recorded claim covers. Mirrors manuscript_engine.unmapped_sentences on the server. */
export function unmappedSentences(project: Project, section: Section) {
  const texts = project.claims.filter(claim => claim.sectionId === section.id && claim.text).map(claim => claim.text);
  return section.body.split(/(?<=[.!?])\s+/).map(text => text.trim())
    .filter(text => text.length >= 20 && !texts.some(claim => claim.includes(text) || text.includes(claim)));
}

function words(text: string) {
  return text.trim() ? text.trim().split(/\s+/).length : 0;
}

const percent = (part: number, whole: number) => whole ? Math.round(part / whole * 100) : null;
const tokens = (text: string) => new Set((text.toLowerCase().match(/[\p{L}\p{N}]{3,}/gu) ?? []));

export function sectionConfidence(project: Project, section: Section): SectionConfidence {
  const generated = section.generated;
  const live = liveClaims(project, section);
  const factual = live.filter(claim => claim.passageId);
  const assessed = factual.filter(claim => ASSESSED.has(claim.status));
  const count = (status: Claim["status"]) => factual.filter(claim => claim.status === status).length;
  const supportedClaims = factual.filter(claim => claim.status === "Supported");
  const tally = generated?.tally;
  const removedFallback = (project.verification?.removed ?? []).filter(item => item.sectionId === section.id).length;
  const counts = {
    total: factual.length, supported: supportedClaims.length, partial: count("Partially supported"),
    unsupported: count("Unsupported"), contradicted: count("Conflicting"), unchecked: count("Not checked"),
    corrected: tally?.revised ?? live.filter(claim => claim.revisedFrom).length,
    removed: tally?.removed ?? removedFallback, rejected: tally?.rejected ?? 0, drafted: tally?.drafted ?? 0,
    // Mapped statements whose text the author has since changed: their earlier check no longer applies.
    changed: project.claims.filter(claim => claim.sectionId === section.id && claim.passageId && claim.text
      && !section.body.includes(claim.text)).length,
    unassessed: generated && !NOT_APPLICABLE_STATES.has(generated.state) ? unmappedSentences(project, section).length : 0,
  };
  const sources = [...new Set(factual.filter(claim => claim.status === "Supported" || claim.status === "Partially supported")
    .map(claim => claim.sourceId).filter(Boolean))];
  const numericClaims = factual.filter(claim => /\d/.test(claim.text));
  const references = new Map((project.references ?? []).map(row => [row.sourceId, row.verified]));
  const identity = { verified: 0, unverified: 0, unknown: 0 };
  for (const source of sources) {
    const verified = references.get(source);
    if (verified === true) identity.verified += 1;
    else if (verified === false) identity.unverified += 1;
    else identity.unknown += 1;
  }
  const missing = generated?.missing ?? [];
  const hasText = Boolean(section.body.trim());
  const role = generated?.role;
  const notes: string[] = [];
  const flat = (text: string) => text.split(/\s+/).join(" ");
  // A review issue applies only while its quoted excerpt is still in the section; an edit that removes it resolves it.
  const issues = (project.review?.issues ?? []).filter(issue => issue.sectionId === section.id && flat(section.body).includes(issue.excerpt));
  // Only a review that actually covered this section counts; a failed or truncated review never reads as "no problems".
  const reviewFailed = Boolean(project.review?.failedSections?.includes(section.id));
  const reviewed = !reviewFailed && project.review?.status !== "failed" && Boolean(project.review?.sections.includes(section.id));
  if (hasText && generated && !NOT_APPLICABLE_STATES.has(generated.state)) {
    if (role === "comparative" && sources.length < 2) notes.push("A comparison needs evidence from at least two sources.");
    if ((role === "abstract" || role === "conclusion") && !factual.length) notes.push("States no evidence-backed findings yet.");
    if (role && !["abstract", "conclusion", "keywords"].includes(role) && words(section.body) < 40) notes.push("Very short for its purpose.");
    if (generated.state === "insufficient_evidence") notes.push("Marked as lacking evidence.");
    for (const issue of issues) notes.push(`${REVIEW_KINDS[issue.kind] ?? "Review note"}: “${issue.excerpt}” ${issue.suggestion}`);
  }
  const relevance = { status: (!hasText || !generated || NOT_APPLICABLE_STATES.has(generated.state) ? "unknown"
    : notes.length ? "attention" : reviewed ? "ok" : "unknown") as "ok" | "attention" | "unknown", notes,
    failed: reviewFailed };
  const coverage = percent(counts.supported, assessed.length);
  const base = {
    sectionId: section.id, coverage, counts, sources, missing, relevance, identity,
    generationSupportRate: counts.drafted ? percent(counts.supported, counts.drafted) : null,
    numeric: { total: numericClaims.length, supported: numericClaims.filter(claim => claim.status === "Supported").length },
    // Text exists: the section is written, whatever its evidence. Evidence state is reported separately.
    complete: hasText,
    legacy: Boolean(generated && !NOT_APPLICABLE_STATES.has(generated.state) && !tally),
    issues: issues.map(({ kind, excerpt, suggestion }) => ({ kind, excerpt, suggestion })),
  };
  const open = counts.unchecked + counts.unassessed + counts.changed;
  let result: Pick<SectionConfidence, "kind" | "label" | "tone" | "badge" | "partiallyAssessed">;
  if (!hasText) {
    result = { kind: "empty", label: "Not written", badge: "Not written", tone: "empty", partiallyAssessed: false };
  } else if (generated && NOT_APPLICABLE_STATES.has(generated.state)) {
    const label = generated.state === "references" ? "Built from cited sources" : generated.state === "author_supplied" ? "Your content" : "From project records";
    result = { kind: "not_applicable", label, badge: label, tone: "neutral", partiallyAssessed: false };
  } else if (!factual.length) {
    // Never a percentage without assessed statements: zero claims is not 100%.
    result = generated
      ? { kind: "needs_evidence", label: "Written — needs stronger evidence", badge: "Needs evidence", tone: "weak", partiallyAssessed: false }
      : { kind: "author", label: counts.changed ? "Edited — not assessed" : "Not assessed", badge: "Not assessed", tone: "neutral", partiallyAssessed: false };
  } else if (!assessed.length) {
    result = { kind: "pending", label: "Verification pending", badge: "Pending", tone: "pending", partiallyAssessed: false };
  } else {
    const tone: ConfidenceTone = coverage! >= coverageThresholds.strong ? "strong" : coverage! >= coverageThresholds.moderate ? "moderate" : "weak";
    // Unchecked, edited or added statements keep the percentage visible but it never reads as covering the whole text.
    result = { kind: "assessed", tone: open && tone === "strong" ? "moderate" : tone, badge: `${coverage}%`, partiallyAssessed: open > 0,
      label: open ? `${coverage}% · partially assessed` : `${coverage}% evidence coverage` };
  }
  const needsAttention = result.tone === "weak" || counts.unsupported + counts.contradicted > 0 || counts.changed > 0 || counts.unassessed > 0
    || relevance.status === "attention" || (result.kind === "empty" && generated?.state === "insufficient_evidence");
  return { ...base, ...result, needsAttention };
}

export type ManuscriptReadiness = {
  sections: { total: number; withText: number; generated: number; deterministic: number; author: number; empty: string[] };
  generationComplete: boolean;
  verification: { complete: boolean; assessed: number; supported: number; partial: number; unchecked: number;
    unresolved: number; removed: number; corrected: number; coverage: number | null; generationSupportRate: number | null };
  repetition: { sectionId: string; otherSectionId: string; text: string }[];
  references: { total: number; verified: number; unverified: number };
  authorReviewed: boolean;
  /** "final": every check passed; "draft": export is permitted only as a marked draft; "unavailable": nothing to export. */
  exportEligibility: "final" | "draft" | "unavailable";
  attention: { sectionId: string; title: string; reasons: string[] }[];
};

/** Sentence pairs in different sections that repeat each other (token overlap), found without a model call. */
/** Internal evidence labels that older drafts (made before the current writing checks) can still contain. */
export const LEAKED_LABEL = /\b(?:IDs?\s*[:#]?\s*[pekr]\d{1,3}|[pekr]\d{1,3}\s*(?:,|and|&)\s*[pekr]\d{1,3}|(?:by|in|from|see|per|referencing|citing)\s+[pekr]\d{1,3})\b/i;

export function crossSectionRepetition(project: Project, threshold = .7) {
  const rows = project.sections.flatMap(section => (section.generated && NOT_APPLICABLE_STATES.has(section.generated.state)) ? []
    : section.body.split(/(?<=[.!?])\s+/).filter(text => text.trim().length > 30).map(text => ({ sectionId: section.id, text, words: tokens(text) })));
  const found: ManuscriptReadiness["repetition"] = [];
  for (let i = 0; i < rows.length; i += 1) {
    for (let j = i + 1; j < rows.length; j += 1) {
      if (rows[i].sectionId === rows[j].sectionId) continue;
      const shared = [...rows[i].words].filter(word => rows[j].words.has(word)).length;
      const union = new Set([...rows[i].words, ...rows[j].words]).size;
      if (union && shared / union >= threshold) found.push({ sectionId: rows[j].sectionId, otherSectionId: rows[i].sectionId, text: rows[j].text });
    }
  }
  return found;
}

export function manuscriptReadiness(project: Project): ManuscriptReadiness {
  const confidence = project.sections.map(section => sectionConfidence(project, section));
  const isReferences = (section: Section) => section.generated?.state === "references" || /^(references|bibliography)$/i.test(section.title.trim());
  const withText = project.sections.filter(section => section.body.trim());
  const empty = project.sections.filter(section => !section.body.trim() && !isReferences(section)).map(section => section.title);
  const sum = (key: keyof SectionConfidence["counts"]) => confidence.reduce((total, row) => total + row.counts[key], 0);
  const assessed = sum("supported") + sum("partial") + sum("unsupported") + sum("contradicted");
  const drafted = sum("drafted");
  const references = project.references ?? [];
  const repetition = crossSectionRepetition(project);
  const unresolved = sum("unsupported") + sum("contradicted");
  const verification = {
    complete: sum("unchecked") === 0 && sum("changed") === 0 && sum("unassessed") === 0 && project.verification?.status === "complete",
    assessed, supported: sum("supported"), partial: sum("partial"), unchecked: sum("unchecked") + sum("changed") + sum("unassessed"), unresolved,
    removed: sum("removed"), corrected: sum("corrected"), coverage: percent(sum("supported"), assessed),
    generationSupportRate: drafted ? percent(sum("supported"), drafted) : null,
  };
  const referenceState = { total: references.length, verified: references.filter(row => row.verified).length,
    unverified: references.filter(row => !row.verified).length };
  const attention = project.sections.map((section, index) => {
    const row = confidence[index];
    const reasons = [
      ...(row.counts.unsupported + row.counts.contradicted ? [`${row.counts.unsupported + row.counts.contradicted} statement(s) not supported by their source`] : []),
      ...(row.counts.changed ? [`${row.counts.changed} edited statement(s) need a new check`] : []),
      ...(row.counts.unassessed ? [`${row.counts.unassessed} added sentence(s) not assessed`] : []),
      ...(row.kind === "pending" ? ["Verification pending"] : []),
      ...(row.kind === "needs_evidence" ? ["Written — needs stronger evidence"] : []),
      ...(row.tone === "weak" && row.kind === "assessed" ? ["Low evidence coverage"] : []),
      ...(!section.body.trim() && !isReferences(section) ? [section.generated?.state === "insufficient_evidence" ? "Not enough evidence to write this section" : "Not written yet"] : []),
      ...row.relevance.notes.filter(note => note !== "Marked as lacking evidence."),
      ...(repetition.some(item => item.sectionId === section.id) ? ["Repeats a statement from another section"] : []),
      ...(LEAKED_LABEL.test(section.body) ? ["Contains internal evidence labels from an earlier draft — regenerate or edit this section"] : []),
    ];
    return { sectionId: section.id, title: section.title || "Untitled section", reasons };
  }).filter(row => row.reasons.length);
  const final = withText.length > 0 && verification.complete && unresolved === 0 && referenceState.unverified === 0 && empty.length === 0;
  return {
    sections: { total: project.sections.length, withText: withText.length,
      generated: confidence.filter(row => ["assessed", "pending", "needs_evidence"].includes(row.kind)).length,
      deterministic: confidence.filter(row => row.kind === "not_applicable").length,
      author: confidence.filter(row => row.kind === "author").length, empty },
    generationComplete: empty.length === 0,
    verification, repetition, references: referenceState,
    authorReviewed: Boolean(project.authorReviewed),
    exportEligibility: !withText.length ? "unavailable" : final ? "final" : "draft",
    attention,
  };
}
