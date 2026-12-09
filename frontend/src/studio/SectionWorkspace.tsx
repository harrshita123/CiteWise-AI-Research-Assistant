import { useEffect, useMemo, useRef, useState } from "react";
import { paperFileUrl } from "../services/papersApi";
import type { Project } from "./model";
import { countWords } from "./model";
import type { OriginalityMatch, OriginalityReport, SectionReview } from "./originality";
import { issueExplanation, openScientificIssues, type ScientificIssue } from "./scientificIssues";
import { applySectionEdit, citationChanges, matchExplanation, paragraphRange, restorePreviousSection, sentenceRange,
  statusTone, wordDiff } from "./sectionEditing";

type Issue = { key: string; start: number; end: number; match?: OriginalityMatch; scientific?: ScientificIssue };
type Comparison = { before: string; after: string; previous?: SectionReview; current?: SectionReview;
  citations: { removed: number; unchecked: number } };

type Props = {
  project: Project; sectionId: string; report?: OriginalityReport; accountReady: boolean; busy: boolean;
  update: (patch: Partial<Project>) => void;
  /** Save the given project and recheck the whole manuscript; resolves to the new report. */
  recheck: (project: Project) => Promise<OriginalityReport | undefined>;
  decide: (match: OriginalityMatch, decision: "resolved" | "dismissed", reason?: string) => Promise<void>;
  onScientific: () => void; onClose: () => void;
};

/** Open issues of one section, in reading order: unresolved matches and flagged scientific statements. */
function sectionIssues(project: Project, sectionId: string, report?: OriginalityReport): Issue[] {
  const body = project.sections.find(row => row.id === sectionId)?.body ?? "";
  const matches = (report?.matches ?? []).filter(row => row.section_id === sectionId && row.review === "open" && !row.permitted
    && row.start >= 0 && row.end <= body.length && body.slice(row.start, row.end) === row.text)
    .map(row => ({ key: `m-${row.id}`, start: row.start, end: row.end, match: row }));
  const science = openScientificIssues(project).filter(row => row.sectionId === sectionId).flatMap(row => {
    const start = body.indexOf(row.text);
    return start < 0 ? [] : [{ key: `s-${row.id}`, start, end: start + row.text.length, scientific: row }];
  });
  return [...matches, ...science].sort((a, b) => a.start - b.start || a.end - b.end);
}

function segments(body: string, issues: Issue[]) {
  const parts: { text: string; issue?: Issue }[] = [];
  let cursor = 0;
  for (const issue of issues) {
    if (issue.end <= cursor) continue;
    const start = Math.max(cursor, issue.start);
    if (start > cursor) parts.push({ text: body.slice(cursor, start) });
    parts.push({ text: body.slice(start, issue.end), issue });
    cursor = issue.end;
  }
  if (cursor < body.length) parts.push({ text: body.slice(cursor) });
  return parts;
}

const percent = (value: number | null | undefined) => typeof value === "number" ? `${value}%` : "Not scored";

export default function SectionWorkspace({ project, sectionId, report, accountReady, busy, update, recheck, decide, onScientific, onClose }: Props) {
  const section = project.sections.find(row => row.id === sectionId);
  const review = report?.section_review?.find(row => row.section_id === sectionId);
  const issues = useMemo(() => sectionIssues(project, sectionId, report), [project, sectionId, report]);
  const [index, setIndex] = useState(0);
  const [mode, setMode] = useState<"review" | "edit">("review");
  const [draft, setDraft] = useState(section?.body ?? "");
  const [reason, setReason] = useState("");
  const [comparison, setComparison] = useState<Comparison>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState<[number, number]>();
  const editor = useRef<HTMLTextAreaElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const dirty = Boolean(section) && draft !== section!.body;
  const current = issues[Math.min(index, Math.max(0, issues.length - 1))];
  const sources = project.candidates;

  useEffect(() => { heading.current?.focus(); }, [sectionId]);
  // Select the requested text once the editor is on screen, and bring it into view.
  useEffect(() => {
    const box = editor.current;
    if (!pending || !box) return;
    box.focus();
    box.setSelectionRange(pending[0], pending[1]);
    setPending(undefined);
  }, [pending, mode]);
  // A saved or restored section replaces the draft only when the author has no unsaved changes.
  useEffect(() => { if (section && !dirty) setDraft(section.body); }, [section?.body]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  if (!section) return <p className="studio-note">This section no longer exists.</p>;

  function close() {
    if (dirty && !window.confirm("Discard your unsaved changes to this section?")) return;
    onClose();
  }
  /** The current issue's range in the draft: its saved offsets, or where its text now is after unsaved edits. */
  function located(): [number, number] {
    if (!current) return [0, 0];
    if (!dirty) return [current.start, current.end];
    const text = section!.body.slice(current.start, current.end);
    const at = draft.indexOf(text);
    return at >= 0 ? [at, at + text.length] : [Math.min(current.start, draft.length), Math.min(current.end, draft.length)];
  }
  function select(range: [number, number]) {
    setMode("edit");
    setPending(range);
  }
  function saveDraft() {
    setError("");
    update(applySectionEdit(project, sectionId, draft));
  }
  async function saveAndRecheck() {
    setError("");
    const before = section!.body;
    const beforeClaims = project.claims.filter(claim => claim.sectionId === sectionId);
    const edited = applySectionEdit(project, sectionId, draft);
    const afterClaims = edited.claims.filter(claim => claim.sectionId === sectionId);
    try {
      const next = await recheck(edited);
      setComparison({ before, after: draft, previous: review, current: next?.section_review?.find(row => row.section_id === sectionId),
        citations: citationChanges(beforeClaims, afterClaims, draft) });
      setMode("review");
      setIndex(0);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The section could not be rechecked.");
    }
  }
  function restore() {
    if (!project.sectionHistory?.[sectionId]?.length) return;
    if (!window.confirm("Restore this section to its text before your last saved edit?")) return;
    const restored = restorePreviousSection(project, sectionId);
    update(restored);
    setDraft(restored.sections.find(row => row.id === sectionId)?.body ?? "");
    setComparison(undefined);
  }

  const tone = review ? statusTone(review.status) : "neutral";
  const canRestore = Boolean(project.sectionHistory?.[sectionId]?.length);
  const source = current?.match?.source;
  const page = source?.page;
  const originalPage = source?.paper_id && typeof page === "number" && Number.isInteger(page) && page > 0
    ? `${paperFileUrl(source.paper_id)}#page=${page}` : "";
  const excerpt = source?.excerpt;
  const sourceRecord = (sourceId?: string) => sources.find(row => row.id === sourceId);

  return <section className="studio-workspace" aria-labelledby="workspace-title"
    onKeyDown={event => { if (event.key === "Escape") { event.stopPropagation(); close(); } }}>
    <header className="studio-workspace-head">
      <button type="button" className="studio-link" onClick={close}>← All sections</button>
      <div className="studio-grow">
        <h3 id="workspace-title" tabIndex={-1} ref={heading}>{section.title}</h3>
        <p className="studio-muted">{review ? review.reason : "Run the check to review this section."}</p>
      </div>
      {review && <span className={`studio-review-chip is-${tone}`}>{review.label}</span>}
      <dl className="studio-workspace-figures">
        <div><dt>Similarity</dt><dd>{percent(review?.similarity)}</dd></div>
        <div><dt>Open issues</dt><dd>{issues.length}</dd></div>
        <div><dt>Words</dt><dd>{countWords(draft)}</dd></div>
      </dl>
    </header>
    {error && <p role="alert" className="studio-note">{error}</p>}

    {comparison && <section className="studio-workspace-compare" aria-label="Before and after">
      <h4>Your revision</h4>
      <dl className="studio-workspace-figures">
        <div><dt>Similarity</dt><dd>{percent(comparison.previous?.similarity)} → {percent(comparison.current?.similarity)}</dd></div>
        <div><dt>Matched passages</dt><dd>{comparison.previous?.open_matches ?? 0} → {comparison.current?.open_matches ?? 0}</dd></div>
        <div><dt>Scientific issues</dt><dd>{comparison.previous?.scientific_issues ?? 0} → {comparison.current?.scientific_issues ?? 0}</dd></div>
        <div><dt>Status</dt><dd>{comparison.previous?.label ?? "Not checked"} → {comparison.current?.label ?? "Not checked"}</dd></div>
      </dl>
      {(comparison.citations.removed > 0 || comparison.citations.unchecked > 0) && <p className="studio-note" role="status">
        {comparison.citations.removed > 0 && `${comparison.citations.removed} cited statement${comparison.citations.removed === 1 ? " was" : "s were"} changed or removed. `}
        {comparison.citations.unchecked > 0 && "Changed statements need their evidence checked again before final export."}</p>}
      {comparison.current?.status !== "eligible" && comparison.current && <p className="studio-muted">{comparison.current.reason}</p>}
      <p className="studio-diff" aria-label="Changes">{wordDiff(comparison.before, comparison.after).map((part, key) =>
        part.kind === "same" ? <span key={key}>{part.text}</span>
          : part.kind === "added" ? <ins key={key}>{part.text}</ins> : <del key={key}>{part.text}</del>)}</p>
      <div className="studio-actions">
        {canRestore && <button type="button" className="studio-button secondary" onClick={restore}>Restore previous version</button>}
        <button type="button" className="studio-button secondary" onClick={() => setComparison(undefined)}>Hide comparison</button>
      </div>
    </section>}

    <div className="studio-workspace-panels">
      <div className="studio-workspace-text">
        <div className="studio-actions">
          <div role="group" aria-label="Issue navigation" className="studio-workspace-nav">
            <button type="button" className="studio-button secondary" disabled={issues.length < 2} aria-label="Previous issue"
              onClick={() => setIndex((index - 1 + issues.length) % issues.length)}>‹</button>
            <span role="status">{issues.length ? `Issue ${Math.min(index, issues.length - 1) + 1} of ${issues.length}` : "No open issues"}</span>
            <button type="button" className="studio-button secondary" disabled={issues.length < 2} aria-label="Next issue"
              onClick={() => setIndex((index + 1) % issues.length)}>›</button>
          </div>
          <span className="studio-grow" />
          <button type="button" className="studio-button secondary" disabled={!current}
            onClick={() => { const [start, end] = located(); select(sentenceRange(draft, start, end)); }}>Edit sentence</button>
          <button type="button" className="studio-button secondary" disabled={!current}
            onClick={() => select(paragraphRange(draft, located()[0]))}>Edit paragraph</button>
          <button type="button" className="studio-button secondary" onClick={() => select([0, 0])}>Edit entire section</button>
        </div>
        {mode === "edit" || dirty
          ? <textarea ref={editor} className="studio-workspace-editor" aria-label={`Edit ${section.title}`} value={draft}
            onChange={event => setDraft(event.target.value)} spellCheck />
          : <p className="studio-originality-text studio-workspace-reading">{segments(section.body, issues).map((part, key) => part.issue
            ? <mark key={key} tabIndex={0} role="button"
              className={`${part.issue.scientific ? "is-scientific" : `severity-${part.issue.match?.severity}`}${current?.key === part.issue.key ? " is-selected" : ""}`}
              aria-label={part.issue.scientific ? "Statement to check against its source" : `Matching text: ${part.issue.match?.source.title}`}
              onClick={() => setIndex(issues.indexOf(part.issue!))}
              onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setIndex(issues.indexOf(part.issue!)); } }}>
              {part.text}</mark> : <span key={key}>{part.text}</span>)}</p>}
        {dirty && <p className="studio-muted" role="status">Unsaved changes. Save as a draft, or save and recheck the manuscript.</p>}
        <div className="studio-actions">
          {mode === "edit" && !dirty && <button type="button" className="studio-button secondary" onClick={() => setMode("review")}>Show highlights</button>}
          {canRestore && !comparison && <button type="button" className="studio-button secondary" onClick={restore}>Restore previous version</button>}
          <span className="studio-grow" />
          {dirty && <button type="button" className="studio-button secondary" onClick={() => setDraft(section.body)}>Discard changes</button>}
          <button type="button" className="studio-button secondary" disabled={!dirty || busy} onClick={saveDraft}>Save draft</button>
          <button type="button" className="studio-button" disabled={!accountReady || busy || !draft.trim()} onClick={() => void saveAndRecheck()}>
            {busy ? "Rechecking…" : dirty ? "Save and recheck" : "Recheck"}</button>
        </div>
      </div>

      <aside className="studio-workspace-source" aria-label="Source and explanation">
        {!current ? <div className="studio-stack">
          <h4>Nothing to review here</h4>
          <p className="studio-muted">{review?.status === "recheck_required" ? "This section changed after the last check. Recheck to update its results."
            : "This section has no open matches or flagged statements under the current policy."}</p>
        </div> : current.match ? <div className="studio-stack">
          <h4>Matching source</h4>
          <p className="studio-workspace-source-title">{current.match.source.kind === "section" ? `Earlier in your manuscript: ${current.match.source.title}` : current.match.source.title || "Source"}</p>
          <p className="studio-muted studio-originality-meta">
            {current.match.source.page ? <span>Page {current.match.source.page}</span> : null}
            {current.match.source.section ? <span>{current.match.source.section}</span> : null}
            {current.match.source.kind === "abstract" ? <span>Abstract only</span> : null}
            <span>{current.match.words} matching words</span>
            <span>{current.match.attributed ? "Cited in your text" : "Not cited in your text"}</span></p>
          {excerpt && <blockquote>{excerpt.before}<mark>{excerpt.matched}</mark>{excerpt.after}</blockquote>}
          <p><strong>What to do:</strong> {matchExplanation(current.match)}</p>
          {originalPage && <a className="studio-button secondary" href={originalPage} target="_blank" rel="noreferrer">
            Open original PDF at page {page}</a>}
          {current.match.source.url && <a className="studio-button secondary" href={current.match.source.url} target="_blank" rel="noreferrer">
            Open publication{current.match.source.doi ? ` (doi:${current.match.source.doi})` : ""}</a>}
          <details className="studio-advanced"><summary>Mark this match</summary>
            <p className="studio-muted">Use this only when no change is needed, for example licensed text or a quotation you have cited.
              The manuscript must be rechecked before formatting.</p>
            <div className="studio-actions">
              <button type="button" className="studio-button secondary" disabled={busy} onClick={() => void decide(current.match!, "resolved")}>Mark resolved</button>
              <input aria-label="Reason for dismissing" placeholder="Reason, for example licensed text" maxLength={500} value={reason}
                onChange={event => setReason(event.target.value)} />
              <button type="button" className="studio-button secondary" disabled={busy || reason.trim().length < 3}
                onClick={() => void decide(current.match!, "dismissed", reason.trim()).then(() => setReason(""))}>Dismiss</button>
            </div>
          </details>
        </div> : <div className="studio-stack">
          <h4>Statement to check</h4>
          <blockquote>{current.scientific!.text}</blockquote>
          {current.scientific!.rules.map(rule => <p key={rule}>{issueExplanation(rule)}</p>)}
          {current.scientific!.reviewPassages.slice(0, 3).map(passage => <blockquote key={passage.passage_id} className="studio-workspace-passage">
            {passage.quote}<small>{sourceRecord(passage.source_id)?.title ?? "Approved source"}{passage.locator ? ` · location ${passage.locator}` : ""}</small>
          </blockquote>)}
          <p className="studio-muted">Correct the statement or its citation here, or open Scientific review to apply a verified correction.</p>
          <button type="button" className="studio-button secondary" onClick={onScientific}>Open scientific review</button>
        </div>}
      </aside>
    </div>
  </section>;
}
