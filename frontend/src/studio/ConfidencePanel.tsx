import { useEffect, useId, useRef, useState } from "react";
import type { Project, Section } from "./model";
import { coverageThresholds, REVIEW_KINDS, sectionConfidence, type SectionConfidence } from "./sectionConfidence";

const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** Compact evidence indicator beside a section heading, with an anchored popover built from saved verification records. */
export function ConfidenceBadge({ project, section, onFindEvidence, onReview, onCorrect }: {
  project: Project; section: Section; onFindEvidence?: () => void; onReview?: () => void; onCorrect?: (excerpt: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const anchor = useRef<HTMLSpanElement>(null);
  const result = sectionConfidence(project, section);
  const assessed = result.counts.supported + result.counts.partial + result.counts.unsupported + result.counts.contradicted;
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !anchor.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", close); };
  }, [open]);
  if (result.kind === "empty" && !section.generated) return null;
  return <span className="studio-confidence-anchor" ref={anchor}>
    <button type="button" className={`studio-confidence studio-confidence-${result.tone}`} aria-expanded={open} aria-controls={panel}
      aria-label={`${result.label}. How this is calculated`} onClick={() => setOpen(!open)}>
      {result.badge}{result.kind === "assessed" && <span> · {result.counts.supported} of {assessed}</span>}<span aria-hidden="true" className="studio-confidence-info">i</span>
    </button>
    {open && <div id={panel} className="studio-confidence-popover" role="dialog" aria-label={`Evidence for ${section.title}`}>
      <ConfidenceSummary project={project} section={section} result={result} />
      <div className="studio-actions">
        {onFindEvidence && (result.tone === "weak" || result.kind === "needs_evidence" || result.missing.length > 0 || result.counts.unsupported > 0) &&
          <button type="button" className="studio-button secondary" onClick={() => { setOpen(false); onFindEvidence(); }}>Find stronger evidence</button>}
        {onReview && (result.partiallyAssessed || result.kind === "pending") &&
          <button type="button" className="studio-button secondary" onClick={() => { setOpen(false); onReview(); }}>Review unchecked statements</button>}
      </div>
      {onCorrect && result.issues.length > 0 && <div className="studio-stack">
        {result.issues.map(issue => <div key={issue.excerpt} className="studio-confidence-issue">
          <small><strong>{REVIEW_KINDS[issue.kind] ?? "Review note"}</strong>: “{issue.excerpt}” {issue.suggestion}</small>
          <button type="button" className="studio-button secondary" onClick={() => { setOpen(false); onCorrect(issue.excerpt); }}>
            Correct from evidence</button>
        </div>)}
      </div>}
      <ConfidenceReport project={project} section={section} result={result} />
    </div>}
  </span>;
}

/** Plain-language result with the actual calculation for this section. */
export function ConfidenceSummary({ result }: { project: Project; section: Section; result: SectionConfidence }) {
  const { counts } = result;
  const assessed = counts.supported + counts.partial + counts.unsupported + counts.contradicted;
  const open = counts.unchecked + counts.unassessed + counts.changed;
  return <div className="studio-stack studio-confidence-summary">
    {result.kind === "assessed" && result.coverage !== null ? <>
      <strong className="studio-confidence-title">{result.coverage}% evidence coverage</strong>
      <p>{counts.supported} out of {plural(assessed, "assessed factual statement")} {counts.supported === 1 ? "is" : "are"} fully supported
        by {plural(result.sources.length, "research paper")}.</p>
      {(counts.partial > 0 || counts.unsupported + counts.contradicted > 0) && <p>
        {counts.partial > 0 && `${plural(counts.partial, "statement")} partly supported. `}
        {counts.unsupported + counts.contradicted > 0 && `${plural(counts.unsupported + counts.contradicted, "statement")} unsupported or conflicting.`}</p>}
      <small>Coverage measures support among assessed statements. Publication verification checks source identity. Neither guarantees factual accuracy.</small>
      <p className="studio-confidence-math">Calculation: ({counts.supported} / {assessed}) × 100 = {result.coverage}%</p>
      {open > 0 && <p><small>This percentage covers only the {assessed} assessed statements; {plural(open, "statement")} in this section
        {open === 1 ? " is" : " are"} not yet checked.</small></p>}
    </> : <>
      <strong className="studio-confidence-title">{result.label}</strong>
      <p>{{
        pending: `${plural(counts.unchecked, "factual statement")} ${counts.unchecked === 1 ? "has" : "have"} not been checked yet, so no percentage is shown.`,
        needs_evidence: "This section has text but no statement in it is backed by an indexed source, so no percentage is shown.",
        author: "This text has no evidence mappings yet. Use Review statements to check it against your sources.",
        not_applicable: "This section is built from your project records or source metadata and makes no factual claims to check.",
        empty: "This section has no text yet.",
        assessed: "No assessed statements remain in this section.",
      }[result.kind]}</p>
    </>}
    {counts.removed > 0 && <p className="studio-note"><small>{plural(counts.removed, "statement")} {counts.removed === 1 ? "was" : "were"} removed
      during review because {counts.removed === 1 ? "its" : "their"} sources did not support {counts.removed === 1 ? "it" : "them"}.
      The percentage describes the text that remains.</small></p>}
    <p><small>Each statement is checked against the source passage it cites: whether the passage supports it, keeps the same
      certainty, uses the same numbers and is attributed to the right study. This is an automated check, not proof of factual accuracy
      or a statistical confidence measure.</small></p>
  </div>;
}

/** Everything else, collapsed by default. */
export function ConfidenceReport({ project, section, result }: { project: Project; section: Section; result: SectionConfidence }) {
  const { counts } = result;
  const titles = new Map(project.candidates.map(source => [source.id, source.title]));
  const unverified = new Set((project.references ?? []).filter(row => !row.verified).map(row => row.sourceId));
  const live = project.claims.filter(claim => claim.sectionId === section.id && claim.passageId && claim.text && section.body.includes(claim.text));
  const supported = live.filter(claim => claim.status === "Supported");
  const attention = live.filter(claim => claim.status !== "Supported");
  const rows: [string, string][] = [
    ["Original generation support", result.legacy ? "Original generation data unavailable"
      : counts.drafted ? `${counts.supported} of ${counts.drafted} drafted statements remain fully supported (${result.generationSupportRate}%)` : "No statements drafted"],
    ["Dropped by writing checks", String(counts.rejected)],
    ["Removed in review", String(counts.removed)],
    ["Contradicted", String(counts.contradicted)],
    ["Corrected from source", String(counts.corrected)],
    ["Edited since check", String(counts.changed)],
    ["Not yet checked", String(counts.unchecked + counts.unassessed)],
    ["Numbers verified", `${result.numeric.supported} of ${result.numeric.total}`],
    ["Publication details", result.sources.length ? `${result.identity.verified} of ${result.sources.length} supporting sources verified` : "No cited sources"],
    ["Purpose checks", result.relevance.status === "attention" ? "Needs attention" : result.relevance.failed ? "Review could not run for this section"
      : result.relevance.status === "ok" ? "No problems found" : "Not reviewed"],
  ];
  return <details className="studio-confidence-report">
    <summary>Detailed verification report</summary>
    <dl className="studio-confidence-counts">{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    {result.relevance.notes.length > 0 && <ul>{result.relevance.notes.map(note => <li key={note}><small>{note}</small></li>)}</ul>}
    {result.missing.length > 0 && <><strong>Evidence the sources did not provide</strong>
      <ul>{result.missing.map(item => <li key={item}><small>{item}</small></li>)}</ul></>}
    {attention.length > 0 && <><strong>Statements needing attention</strong>
      <ul>{attention.map(claim => <li key={claim.id}><small><strong>{claim.status}</strong> · {claim.text}</small>{claim.reason && <p><small>{claim.reason}</small></p>}</li>)}</ul></>}
    {supported.length > 0 && <details><summary>View supporting evidence ({supported.length})</summary>
      <ul>{supported.map(claim => <li key={claim.id}><small>{claim.text}</small>
        {claim.passage && <blockquote><small>{claim.passage}</small></blockquote>}
        <small className="studio-muted">{titles.get(claim.sourceId) ?? "Approved source"}{claim.locator ? ` · ${/^\d+$/.test(claim.locator) ? `p. ${claim.locator}` : claim.locator}` : ""}
          {unverified.has(claim.sourceId) ? " · publication details not yet verified" : ""}</small></li>)}</ul></details>}
    <p><small>Colours use display thresholds ({coverageThresholds.strong}% and {coverageThresholds.moderate}%) chosen for readability, not statistical cut-offs.</small></p>
  </details>;
}
