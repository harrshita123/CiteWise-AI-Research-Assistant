import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import type { Paper } from "../services/papersApi";
import { countWords, migrateInlineCitations, restore, sectionStatus, snapshot, type Project } from "./model";
import LiteratureMatrix from "./LiteratureMatrix";
import ManuscriptGenerator, { type SectionRequest } from "./ManuscriptGenerator";
import type { SectionAction } from "./orchestraApi";
import ResearchAssistant from "./ResearchAssistant";
import type { OrchestraRun } from "./orchestraApi";
import { SourceCard, SourceWorkspace } from "./StudioSources";
import { ConfidenceBadge } from "./ConfidencePanel";
import SectionEvidenceSearch from "./SectionEvidenceSearch";
import { sectionConfidence, unmappedSentences } from "./sectionConfidence";
import { Outline, TraceView } from "./StudioWizard";

const recording = import.meta.env.MODE === "recording";

type Update = (patch: Partial<Project>) => void;
const tools = ["Literature matrix", "Edit outline", "Add sources", "Reference paper", "Versions"] as const;
const accessLabels: Record<string, string> = {
  evidence_indexed: "Full text indexed", full_text_retrieved: "Full text retrieved", full_text_unavailable: "Full text unavailable",
  processing_failed: "Could not process",
};

function SectionText({ value, readOnly, onChange, onSelect, onFocus }: {
  value: string; readOnly: boolean; onChange: (value: string) => void; onSelect: (text: string) => void; onFocus: () => void;
}) {
  const input = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const element = input.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.max(element.scrollHeight, 72)}px`;
  }, [value]);
  return <textarea ref={input} className="studio-manuscript-text" value={value} readOnly={readOnly} rows={3}
    placeholder={readOnly ? "" : "Write here, or generate this section."}
    onFocus={onFocus} onChange={event => onChange(event.target.value)}
    onSelect={event => onSelect(event.currentTarget.value.slice(event.currentTarget.selectionStart, event.currentTarget.selectionEnd))} />;
}

/** Contextual actions for one section; each runs on that section only and keeps the rest of the manuscript as it is. */
function SectionMenu({ hasText, disabled, canRestore, onAction }: { hasText: boolean; disabled: boolean; canRestore: boolean;
  onAction: (action: SectionAction | "find" | "restore" | "assistant") => void }) {
  const menu = useRef<HTMLDetailsElement>(null);
  const choose = (action: SectionAction | "find" | "restore" | "assistant") => { menu.current?.removeAttribute("open"); onAction(action); };
  return <details className="studio-section-menu" ref={menu}>
    <summary aria-label="Section actions">Section actions</summary>
    <div role="menu">
      <button role="menuitem" type="button" disabled={disabled} onClick={() => choose("regenerate")}>{hasText ? "Regenerate section" : "Write this section"}</button>
      {recording ? <button role="menuitem" type="button" onClick={() => choose("assistant")}>Writing assistant</button> : <>
        <button role="menuitem" type="button" disabled={disabled || !hasText} onClick={() => choose("expand")}>Expand with evidence</button>
        <button role="menuitem" type="button" disabled={disabled || !hasText} onClick={() => choose("improve")}>Improve writing</button>
      </>}
      <button role="menuitem" type="button" onClick={() => choose("find")}>Find stronger evidence</button>
      <button role="menuitem" type="button" disabled={disabled || !hasText} onClick={() => choose("review")}>Review statements</button>
      {canRestore && <button role="menuitem" type="button" disabled={disabled} onClick={() => choose("restore")}>Restore previous version</button>}
    </div>
  </details>;
}

export default function StudioEditor({ project, missingPrepared, update, papers, libraryState, refresh, saved, accountReady, syncProject, adoptServerCopy, onResearch, onReview, onGenerationChange }: {
  project: Project; missingPrepared?: boolean; update: Update; papers: Paper[]; libraryState: string; refresh: () => void; saved: boolean; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>; adoptServerCopy: (project: Project, version: number) => void;
  onResearch: () => void; onReview: () => void;
  onGenerationChange: (projectId: string) => void;
}) {
  const [left, setLeft] = useState(true);
  const [right, setRight] = useState(false);
  const [assistantOpened, setAssistantOpened] = useState(false);
  function toggleAssistant(open: boolean) {
    if (open) setAssistantOpened(true);
    setRight(open);
  }
  const [editing, setEditing] = useState("");
  const [tool, setTool] = useState<typeof tools[number] | "">("");
  const [run, setRun] = useState<OrchestraRun>();
  const [focused, setFocused] = useState(project.current || project.sections[0]?.id || "");
  const [selection, setSelection] = useState("");
  const generating = run?.status === "pending" || run?.status === "running";
  const currentWriting = generating ? run?.stage_sections?.[run.cursor] : undefined;
  const preview = generating ? run?.recording_preview : undefined;
  const [request, setRequest] = useState<SectionRequest>();
  const [evidenceFor, setEvidenceFor] = useState("");
  // Undo of the last section action: the saved previous text, statements and status (no model call).
  function restoreSection(sectionId: string) {
    const history = project.sectionHistory?.[sectionId] ?? [];
    const previous = history.at(-1);
    if (!previous || !window.confirm("Restore this section to its version before the last change?")) return;
    update({
      sections: project.sections.map(section => section.id === sectionId
        ? { ...section, body: previous.body, generated: previous.generated ?? undefined } : section),
      claims: [...project.claims.filter(claim => claim.sectionId !== sectionId), ...previous.claims],
      sectionHistory: { ...project.sectionHistory, [sectionId]: history.slice(0, -1) },
    });
  }
  function sectionAction(sectionId: string, action: SectionAction, excerpt?: string) {
    const section = project.sections.find(item => item.id === sectionId);
    if (!section) return;
    let replace = false;
    if (recording && action === "regenerate" && section.body.trim()) {
      if (!window.confirm(`Restore the original prepared text for "${section.title}"? Your current text will remain in section history.`)) return;
      replace = true;
    } else if ((action === "regenerate" || action === "improve") && unmappedSentences(project, section).length) {
      if (!window.confirm(`"${section.title}" contains text you wrote. Replace the whole section with a new evidence-based draft?`)) return;
      replace = true;
    }
    setFocused(sectionId);
    setRequest({ sectionId, action, replace, nonce: Date.now(), excerpt });
  }
  const onRunChange = useCallback((next: OrchestraRun | undefined) => {
    setRun(next);
    onGenerationChange(next?.status === "pending" || next?.status === "running" ? project.id : "");
  }, [onGenerationChange, project.id]);

  // Older drafts stored citation markers inside the text. Move them into claim mappings once.
  const migrated = useRef(false);
  useEffect(() => {
    if (migrated.current) return;
    migrated.current = true;
    const patch = migrateInlineCitations(project);
    if (patch) update(patch);
  }, [project, update]);

  const approved = project.candidates.filter(source => project.approved.includes(source.id));

  const words = project.sections.reduce((sum, section) => sum + countWords(section.body), 0) + countWords(preview?.text ?? "");
  const panelStyles = { "--studio-left": left ? "190px" : "0px", "--studio-right": right ? "265px" : "0px" } as CSSProperties;

  // Opening Write from Review & Export with a chosen section scrolls straight to it.
  useEffect(() => {
    if (project.current && project.current !== project.sections[0]?.id) document.getElementById("studio-section-" + project.current)?.scrollIntoView({ block: "start" });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function edit(sectionId: string, body: string) {
    // Only statements whose mapped text the edit changed lose their check; the rest of the section keeps its verification.
    const changed = project.claims.filter(claim => claim.sectionId === sectionId && claim.text && claim.status !== "Not checked"
      && !body.includes(claim.text) && project.sections.find(section => section.id === sectionId)?.body.includes(claim.text));
    const ids = new Set(changed.map(claim => claim.id));
    const edited = project.sections.find(section => section.id === sectionId);
    const changesSummaryBasis = edited && !/^(abstract|conclusion|keywords|references|bibliography)$/i.test(edited.title.trim())
      && project.sections.some(section => /^(abstract|conclusion)$/i.test(section.title.trim()) && section.body.trim());
    update({
      ...(changesSummaryBasis && { summaryNeedsReview: true }),
      sections: project.sections.map(section => section.id === sectionId ? { ...section, body,
        ...(section.generated && changed.length && section.generated.state !== "references" && { generated: { ...section.generated, state: "pending_verification" as const } }) } : section),
      ...(changed.length && { claims: project.claims.map(claim => ids.has(claim.id) ? { ...claim, status: "Not checked" as const } : claim) }),
    });
  }

  return <>
    <div className="studio-actions studio-editor-controls">
      <button className="studio-button secondary" type="button" aria-expanded={left} onClick={() => setLeft(!left)}>{left ? "Hide outline" : "Show outline"}</button>
      <span className="studio-grow" />
      <small role="status">{generating ? "Generating · sections save automatically" : saved ? "All changes saved" : "Saving…"} · {words} words</small>
      <button className="studio-button secondary" type="button" aria-expanded={right} onClick={() => toggleAssistant(!right)}>{right ? "Hide assistant" : "Show assistant"}</button>
    </div>
    <div className="studio-editor" style={panelStyles}>
      <aside className="studio-panel studio-editor-left studio-stack" hidden={!left} aria-label="Outline and sources">
        <h3>Outline</h3>
        <nav aria-label="Manuscript sections" className="studio-outline-nav">{project.sections.map(section => {
          const confidence = sectionConfidence(project, section);
          const status = currentWriting === section.id ? { label: preview?.phase === "checking" ? "Checking evidence" : "Writing", tone: "pending" as const }
            : confidence.kind === "assessed" || confidence.kind === "pending" ? { label: confidence.label,
              tone: confidence.tone === "strong" ? "verified" as const : confidence.tone === "pending" ? "pending" as const : confidence.tone === "weak" ? "warning" as const : "moderate" as const }
            : confidence.kind === "empty" ? { label: "Not written", tone: "empty" as const } : sectionStatus(section);
          return <button key={section.id} className="studio-step" type="button" aria-current={(currentWriting || focused) === section.id ? "true" : undefined}
            onClick={() => { setFocused(section.id); document.getElementById("studio-section-" + section.id)?.scrollIntoView({ block: "start", behavior: "smooth" }); }}>
            {section.title || "Untitled section"}<small className={`studio-status studio-status-${status.tone}`}>{status.label}
              {currentWriting !== section.id && confidence.kind === "assessed" &&
                ` · ${confidence.counts.supported} of ${confidence.counts.supported + confidence.counts.partial + confidence.counts.unsupported + confidence.counts.contradicted}`}</small></button>;
        })}</nav>
        <details className="studio-advanced"><summary>Sources</summary>
        <ul className="studio-source-list">{approved.map(source => <li key={source.id}>
          <span>{source.title}</span>
          <small>{source.fullTextStatus ? accessLabels[source.fullTextStatus] : source.paperId ? "Library PDF" : "Metadata only"}</small>
        </li>)}</ul>
        <button type="button" className="studio-button secondary" disabled={generating} onClick={onResearch}>Find more sources</button></details>
        <details className="studio-advanced"><summary>Research tools</summary>
          <div className="studio-stack">{tools.map(item => <button key={item} type="button" className="studio-button secondary"
            aria-pressed={tool === item} onClick={() => setTool(tool === item ? "" : item)}>{item}</button>)}</div>
        </details>
      </aside>
      <section className="studio-panel studio-editor-main studio-stack" aria-label="Manuscript">
        <ManuscriptGenerator project={project} missingPrepared={missingPrepared} accountReady={accountReady} syncProject={syncProject} adoptServerCopy={adoptServerCopy}
          onRunChange={onRunChange} onResearch={onResearch} onReview={onReview} request={request}
          onRequestTaken={() => setRequest(undefined)} />
        {!generating && <details className="studio-advanced"><summary>Edit manuscript title</summary>
          <label><span className="studio-visually-hidden">Paper title</span><input className="studio-paper-title"
            placeholder="Untitled paper" value={project.title} onChange={event => update({ title: event.target.value })} /></label>
        </details>}
        {tool && <section className="studio-item studio-stack" aria-label={tool}>
          <div className="studio-actions"><h3 className="studio-grow">{tool}</h3>
            <button type="button" className="studio-button secondary" onClick={() => setTool("")}>Close</button></div>
          {tool === "Literature matrix" && <LiteratureMatrix project={project} update={update} readOnly={generating} />}
          {tool === "Edit outline" && (generating ? <p>Wait for generation to finish before editing the outline.</p> : <Outline project={project} update={update} />)}
          {tool === "Add sources" && <>
            {libraryState === "failed" && <button className="studio-button secondary" type="button" onClick={refresh}>Retry loading library</button>}
            <SourceWorkspace project={project} update={update} papers={papers} />
          </>}
          {tool === "Reference paper" && (project.reference ? <TraceView project={project} update={update} /> : <p>This project has no reference paper.</p>)}
          {tool === "Versions" && <div className="studio-stack">
            <button className="studio-button secondary" type="button" disabled={generating} onClick={() => update({ versions: [snapshot(project), ...project.versions] })}>Save a version</button>
            {project.versions.map(version => <article className="studio-item" key={version.id}>
              <strong>{version.title || "Untitled draft"}</strong><small>{new Date(version.date).toLocaleString()}</small>
              <button className="studio-button secondary" type="button" disabled={generating} onClick={() => update(restore(project, version))}>Restore this version</button>
            </article>)}
          </div>}
        </section>}
        <article className="studio-document" aria-label="Manuscript text">
          {project.sections.map(section => {
            const references = /^(references|bibliography)$/i.test(section.title.trim());
            const writing = currentWriting === section.id;
            const text = preview?.sectionId === section.id ? preview.text : section.body;
            const editable = !references && !generating;
            return <section className="studio-document-section" data-writing={writing || undefined} id={"studio-section-" + section.id} key={section.id}>
              <div className="studio-section-heading"><h2>{section.title || "Untitled section"}</h2>
                {writing && <small className="studio-status studio-status-pending">{preview?.phase === "checking" ? "Checking evidence" : "Writing"}</small>}
                {!writing && <ConfidenceBadge project={project} section={section} onFindEvidence={() => setEvidenceFor(section.id)}
                  onReview={() => sectionAction(section.id, "review")} onCorrect={excerpt => sectionAction(section.id, "correct", excerpt)} />}
                {!generating && !references && section.generated?.state !== "deterministic" && section.generated?.state !== "author_supplied" &&
                  <SectionMenu hasText={Boolean(section.body.trim())} disabled={!accountReady}
                    canRestore={Boolean(project.sectionHistory?.[section.id]?.length)}
                    onAction={action => action === "find" ? setEvidenceFor(section.id) : action === "restore" ? restoreSection(section.id)
                      : action === "assistant" ? (setFocused(section.id), setSelection(""), toggleAssistant(true))
                        : sectionAction(section.id, action)} />}
                {editable && <button className="studio-button secondary studio-edit-section" type="button" aria-expanded={editing === section.id}
                  onClick={() => { setFocused(section.id); setEditing(editing === section.id ? "" : section.id); }}>
                  {editing === section.id ? "Done editing" : "Edit"}</button>}</div>
              {project.summaryNeedsReview && /^(abstract|conclusion)$/i.test(section.title.trim()) &&
                <p className="studio-note">Review this summary after changes to the manuscript.</p>}
              {section.generated?.revision && section.generated.revision.status !== "improved" && !generating &&
                <p className="studio-muted studio-revision-note" role="status"><small>{section.generated.revision.reverted
                  ? "Improve writing would have removed verified information, so the previous version was kept."
                  : `Improve writing kept ${section.generated.revision.restored} verified statement${section.generated.revision.restored === 1 ? "" : "s"} the rewrite had dropped.`}</small></p>}
              {evidenceFor === section.id && !generating && <SectionEvidenceSearch project={project} sectionId={section.id} update={update}
                syncProject={syncProject} onClose={() => setEvidenceFor("")}
                onUse={action => { setEvidenceFor(""); sectionAction(section.id, action); }} />}
              {editable && editing === section.id ? <SectionText value={section.body} readOnly={false}
                onFocus={() => { setFocused(section.id); setSelection(""); }}
                onChange={value => edit(section.id, value)} onSelect={setSelection} />
                : text ? <div className="studio-writing-prose" onMouseUp={event => {
                  const selected = window.getSelection();
                  if (selected && event.currentTarget.contains(selected.anchorNode)) {
                    setFocused(section.id);
                    setSelection(selected.toString());
                  }
                }}>{text}</div>
                : <p className="studio-muted">{references ? "References are added from the sources your manuscript uses." : writing ? "Preparing this section…" : "Not written"}</p>}
              {section.generated?.missing?.length && !generating ? <details className="studio-advanced studio-missing">
                <summary>Evidence the sources did not provide ({section.generated.missing.length})</summary>
                <ul>{section.generated.missing.map(item => <li key={item}>{item}</li>)}</ul>
              </details> : null}
              {section.generated?.state === "insufficient_evidence" && !section.body.trim() &&
                <div className="studio-actions"><p className="studio-muted studio-grow">Not enough indexed evidence for this section.
                  Add sources with accessible full text, or write it yourself.</p>
                  <button type="button" className="studio-button secondary" disabled={generating} onClick={onResearch}>Find accessible sources</button></div>}
            </section>;
          })}
          {!project.sections.length && <p>Your outline is empty. Use Research tools → Edit outline, or prepare your research first.</p>}
        </article>
      </section>
      <aside className="studio-panel studio-editor-right" hidden={!right} aria-label="Research assistant">
        {(assistantOpened || !recording) && <ResearchAssistant project={project} sectionId={focused} selection={selection} update={update} accountReady={accountReady}
          generating={generating} syncProject={syncProject} onResearch={onResearch}
          onSectionAction={sectionAction} onRestore={restoreSection} />}
        {approved.length > 0 && <details className="studio-advanced"><summary>Source details</summary>
          {approved.map(source => <SourceCard key={source.id} source={source} />)}</details>}
      </aside>
    </div>
  </>;
}
