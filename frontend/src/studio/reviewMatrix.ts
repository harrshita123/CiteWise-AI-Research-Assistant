import type { Project, Source } from "./model";

export type ReviewColumn = { id: string; label: string };
export type LiteratureReview = { columns: ReviewColumn[]; notes: Record<string, Record<string, string>>;
  /** Values CiteWise wrote; a cell is refreshed only while it still equals this (author edits are kept). */
  generated?: Record<string, Record<string, string>>; assisted?: Record<string, string> };
const EMPTY_CELLS = new Set(["", "Not reported", "Not found in retrieved passages"]);

const defaults: ReviewColumn[] = [
  { id: "methods", label: "Methods" },
  { id: "findings", label: "Findings" },
  { id: "limitations", label: "Limitations" },
  { id: "locator", label: "Evidence locator" },
];

const extractedLabels: Record<string, string> = {
  objective: "Research objective", population: "Dataset or population", sample_size: "Sample size", metrics: "Evaluation metrics",
  contribution: "Contribution", conflict: "Conflicting evidence",
};

export function withExtractedReviewNote(review: LiteratureReview, sourceId: string, columnId: string, value: string) {
  const label = extractedLabels[columnId];
  const ready = label && !review.columns.some(column => column.id === columnId)
    ? { ...review, columns: [...review.columns, { id: columnId, label }] } : review;
  return withReviewNote(ready, sourceId, columnId, value);
}

export function reviewFor(project: Pick<Project, "literatureReview">): LiteratureReview {
  return project.literatureReview ?? { columns: defaults, notes: {} };
}

export function withReviewNote(review: LiteratureReview, sourceId: string, columnId: string, value: string) {
  if (!review.columns.some(column => column.id === columnId)) return review;
  return { ...review, notes: { ...review.notes, [sourceId]: { ...review.notes[sourceId], [columnId]: value } } };
}

function csvCell(value: string) {
  const safe = /^[\t\r\n]|^\s*[=+\-@]/u.test(value) ? "'" + value : value;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function reviewCsv(sources: Source[], review: LiteratureReview) {
  const header = ["Title", "Authors", "Year", "Venue", "DOI", "Publication URL", "Source", ...review.columns.map(column => column.label)];
  const rows = sources.map(source => [
    source.title, source.authors, source.date, source.venue ?? "", source.doi ?? "", source.url,
    source.providers?.join(" / ") || source.provenance,
    ...review.columns.map(column => review.notes[source.id]?.[column.id] ?? ""),
  ]);
  return [header, ...rows].map(row => row.map(csvCell).join(",")).join("\r\n");
}

/** Fill extracted matrix values without overwriting notes the author already wrote. */
export function mergeExtractedMatrix(current: LiteratureReview | undefined, extracted: LiteratureReview): LiteratureReview {
  const base = current ?? { columns: [], notes: {} };
  const columns = [...base.columns];
  for (const column of extracted.columns) if (!columns.some(item => item.id === column.id)) columns.push(column);
  const notes: LiteratureReview["notes"] = { ...base.notes };
  const generated: NonNullable<LiteratureReview["generated"]> = { ...(base.generated ?? {}) };
  for (const [source, row] of Object.entries(extracted.notes)) {
    const existing = { ...(notes[source] ?? {}) };
    const written = { ...(generated[source] ?? {}) };
    for (const [column, value] of Object.entries(row)) {
      const current = existing[column]?.trim() ?? "";
      if (EMPTY_CELLS.has(current) || current === written[column]) {
        existing[column] = value;
        written[column] = value;
      }
    }
    notes[source] = existing;
    generated[source] = written;
  }
  return { ...base, columns, notes, generated };
}
