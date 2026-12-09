// Pure helpers for the section editing workspace in Plagiarism & Originality (no network, no model).
import type { Claim, Project, SectionSnapshot } from "./model";
import type { OriginalityMatch, SectionReview } from "./originality";

export type DiffPart = { kind: "same" | "added" | "removed"; text: string };

/** Word-level difference between two versions of a section; long texts fall back to a single replacement. */
export function wordDiff(before: string, after: string): DiffPart[] {
  const a = before.split(/(\s+)/u).filter(Boolean);
  const b = after.split(/(\s+)/u).filter(Boolean);
  if (a.length * b.length > 4_000_000) return [{ kind: "removed", text: before }, { kind: "added", text: after }];
  const rows = a.length + 1;
  const cols = b.length + 1;
  const table = new Uint32Array(rows * cols);
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      table[i * cols + j] = a[i] === b[j] ? table[(i + 1) * cols + j + 1] + 1
        : Math.max(table[(i + 1) * cols + j], table[i * cols + j + 1]);
    }
  }
  const parts: DiffPart[] = [];
  const push = (kind: DiffPart["kind"], text: string) => {
    const last = parts.at(-1);
    if (last && last.kind === kind) last.text += text; else parts.push({ kind, text });
  };
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { push("same", a[i]); i++; j++; }
    else if (table[(i + 1) * cols + j] >= table[i * cols + j + 1]) push("removed", a[i++]);
    else push("added", b[j++]);
  }
  while (i < a.length) push("removed", a[i++]);
  while (j < b.length) push("added", b[j++]);
  return parts;
}

/** Character range of the sentence(s) containing [start, end). */
export function sentenceRange(body: string, start: number, end: number): [number, number] {
  let from = start;
  while (from > 0 && !/[.!?]\s/u.test(body.slice(from - 2, from)) && body[from - 1] !== "\n") from--;
  let to = Math.max(end, start);
  while (to < body.length && !/[.!?]/u.test(body[to - 1] ?? "") ) to++;
  return [from, Math.min(body.length, to)];
}

/** Character range of the paragraph containing an offset (paragraphs are separated by blank lines or line breaks). */
export function paragraphRange(body: string, offset: number): [number, number] {
  const before = body.lastIndexOf("\n", Math.max(0, offset - 1));
  const after = body.indexOf("\n", offset);
  return [before < 0 ? 0 : before + 1, after < 0 ? body.length : after];
}

const CATEGORY_HELP: Record<string, string> = {
  exact_overlap: "These words appear in the same order in the source and are not cited. Rewrite the idea in your own words and cite the source.",
  cited_excessive_copy: "The source is cited, but too much of its wording is copied. Quote the key phrase or summarise it in your own words.",
  near_duplicate: "This passage closely follows the source's wording. Summarise the finding in your own words and keep the citation.",
  missing_attribution: "This wording comes from a source that is not cited here. Add the citation, or rewrite and cite it.",
  close_paraphrase: "This sentence follows the source's structure closely. Consider restating it more independently.",
  repeated_content: "This text repeats another part of your manuscript. Keep it in one place, or say it differently here.",
  properly_quoted: "A quotation with its source. No change is needed.",
  standard_phrase: "Common wording in this field. No change is needed.",
  human_review: "CiteWise could not decide this automatically. Check whether it needs a citation or rewording.",
};

/** What is wrong and how to fix it, in plain words, for a matched passage. */
export function matchExplanation(match: Pick<OriginalityMatch, "category" | "category_label" | "action">) {
  return CATEGORY_HELP[match.category] || match.action || match.category_label;
}

const STATUS_TONE: Record<SectionReview["status"], "ok" | "warn" | "danger" | "neutral"> = {
  eligible: "ok", needs_originality_review: "danger", needs_scientific_review: "danger", author_review_required: "warn",
  insufficient_evidence: "warn", recheck_required: "neutral", not_checked: "neutral",
};
export const statusTone = (status: SectionReview["status"]) => STATUS_TONE[status] ?? "neutral";
export const needsReview = (row: SectionReview) => row.status !== "eligible" && row.status !== "not_checked";

const STATUS_RANK: Record<SectionReview["status"], number> = { needs_originality_review: 0, needs_scientific_review: 1,
  author_review_required: 2, insufficient_evidence: 3, recheck_required: 4, eligible: 5, not_checked: 6 };

/** Sections ordered for review, in the same order the server recommends: most severe status, then the most serious
 * findings, then manuscript order. */
export function reviewOrder(rows: SectionReview[]) {
  return rows.map((row, index) => ({ row, index })).sort((x, y) => (STATUS_RANK[x.row.status] ?? 6) - (STATUS_RANK[y.row.status] ?? 6)
    || y.row.high_severity - x.row.high_severity || y.row.blocking_matches - x.row.blocking_matches
    || y.row.scientific_issues - x.row.scientific_issues || x.index - y.index).map(item => item.row);
}

/** A change time later than the project's last one, so saving never mistakes an edit for the copy already stored. */
const touched = (project: Project) => new Date(Math.max(Date.now(), (Date.parse(project.updated) || 0) + 1)).toISOString();

/**
 * Apply an author's edit to one section. The previous text is kept for Restore, and only statements whose wording
 * the edit removed lose their verification; every other statement keeps its check. Nothing else changes.
 */
export function applySectionEdit(project: Project, sectionId: string, body: string, runId = "author-edit"): Project {
  const section = project.sections.find(row => row.id === sectionId);
  if (!section || section.body === body) return project;
  const sectionClaims = project.claims.filter(claim => claim.sectionId === sectionId);
  const changed = sectionClaims.filter(claim => claim.text && claim.status !== "Not checked" && section.body.includes(claim.text)
    && !body.includes(claim.text));
  const ids = new Set(changed.map(claim => claim.id));
  const previous: SectionSnapshot = { runId, body: section.body, generated: section.generated ?? null,
    claims: sectionClaims.map(claim => ({ ...claim })) };
  const history = [...(project.sectionHistory?.[sectionId] ?? []), previous].slice(-10);
  return {
    ...project,
    updated: touched(project),
    sections: project.sections.map(row => row.id === sectionId ? {
      ...row, body,
      ...(row.generated && changed.length && row.generated.state !== "references" && {
        generated: { ...row.generated, state: "pending_verification" as const } }),
    } : row),
    claims: changed.length ? project.claims.map(claim => ids.has(claim.id) ? { ...claim, status: "Not checked" as const } : claim)
      : project.claims,
    sectionHistory: { ...project.sectionHistory, [sectionId]: history },
  };
}

/** Restore the section text saved before the last edit (and its statements); returns the project unchanged if none. */
export function restorePreviousSection(project: Project, sectionId: string): Project {
  const history = project.sectionHistory?.[sectionId] ?? [];
  const previous = history.at(-1);
  if (!previous) return project;
  return {
    ...project,
    updated: touched(project),
    sections: project.sections.map(row => row.id === sectionId ? { ...row, body: previous.body, generated: previous.generated ?? undefined } : row),
    claims: [...project.claims.filter(claim => claim.sectionId !== sectionId), ...previous.claims],
    sectionHistory: { ...project.sectionHistory, [sectionId]: history.slice(0, -1) },
  };
}

/** Statements whose citation the edit affected: removed from the text, or now unchecked. */
export function citationChanges(before: Claim[], after: Claim[], body: string) {
  const removed = before.filter(claim => claim.text && !body.includes(claim.text)).length;
  const unchecked = after.filter(claim => claim.status === "Not checked").length - before.filter(claim => claim.status === "Not checked").length;
  return { removed, unchecked: Math.max(0, unchecked) };
}
