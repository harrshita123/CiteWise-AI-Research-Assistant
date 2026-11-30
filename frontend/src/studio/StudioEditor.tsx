import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import type { Paper } from "../services/papersApi";
import { countWords, migrateInlineCitations, restore, sectionStatus, snapshot, type Project } from "./model";
import LiteratureMatrix from "./LiteratureMatrix";
import ManuscriptGenerator from "./ManuscriptGenerator";
import ResearchAssistant from "./ResearchAssistant";
import type { OrchestraRun } from "./orchestraApi";
import { SourceCard, SourceWorkspace } from "./StudioSources";
import { Outline, TraceView } from "./StudioWizard";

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

export default function StudioEditor({ project, update, papers, libraryState, refresh, saved, accountReady, syncProject, adoptServerCopy, onResearch, onReview, onGenerationChange }: {
  project: Project; update: Update; papers: Paper[]; libraryState: string; refresh: () => void; saved: boolean; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>; adoptServerCopy: (project: Project, version: number) => void;
  onResearch: () => void; onReview: () => void;
  onGenerationChange: (projectId: string) => void;
}) {
  const [left, setLeft] = useState(true);
  const [right, setRight] = useState(true);
  const [tool, setTool] = useState<typeof tools[number] | "">("");
  const [run, setRun] = useState<OrchestraRun>();
  const [focused, setFocused] = useState(project.current || project.sections[0]?.id || "");
  const [selection, setSelection] = useState("");
  const generating = run?.status === "pending" || run?.status === "running";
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
  const indexed = approved.filter(source => source.fullTextStatus === "evidence_indexed" ||
    (source.paperId && papers.some(paper => paper.id === source.paperId && paper.status === "ready")));
  const words = project.sections.reduce((sum, section) => sum + countWords(section.body), 0);
  const panelStyles = { "--studio-left": left ? "250px" : "0px", "--studio-right": right ? "280px" : "0px" } as CSSProperties;

  function edit(sectionId: string, body: string) {
    update({
      sections: project.sections.map(section => section.id === sectionId ? { ...section, body,
        ...(section.generated && { generated: { ...section.generated, state: section.generated.state === "references" ? "references" : "pending_verification" } }) } : section),
      // A mapped claim whose text was edited away needs to be checked again.
      claims: project.claims.map(claim => claim.sectionId === sectionId && !body.includes(claim.text) && claim.status !== "Not checked"
        ? { ...claim, status: "Not checked" } : claim),
    });
  }

  return <>
    <div className="studio-actions studio-editor-controls">
      <button className="studio-button secondary" type="button" aria-expanded={left} onClick={() => setLeft(!left)}>{left ? "Hide outline" : "Show outline"}</button>
      <span className="studio-grow" />
      <small role="status">{generating ? "Generating · sections save automatically" : saved ? "All changes saved" : "Saving…"} · {words} words</small>
      <button className="studio-button secondary" type="button" aria-expanded={right} onClick={() => setRight(!right)}>{right ? "Hide assistant" : "Show assistant"}</button>
    </div>
    <div className="studio-editor" style={panelStyles}>
      <aside className="studio-panel studio-editor-left studio-stack" hidden={!left} aria-label="Outline and sources">
        <h3>Outline</h3>
        <nav aria-label="Manuscript sections" className="studio-outline-nav">{project.sections.map(section => {
          const status = generating && run?.stage_sections?.[run.cursor] === section.id ? { label: "Writing…", tone: "pending" as const } : sectionStatus(section);
          return <button key={section.id} className="studio-step" type="button" aria-current={focused === section.id ? "true" : undefined}
            onClick={() => { setFocused(section.id); document.getElementById("studio-section-" + section.id)?.scrollIntoView({ block: "start", behavior: "smooth" }); }}>
            {section.title || "Untitled section"}<small className={`studio-status studio-status-${status.tone}`}>{status.label}</small></button>;
        })}</nav>
        <h3>Sources</h3>
        <p><small>{indexed.length} of {approved.length} approved sources have full-text evidence.</small></p>
        <ul className="studio-source-list">{approved.map(source => <li key={source.id}>
          <span>{source.title}</span>
          <small>{source.fullTextStatus ? accessLabels[source.fullTextStatus] : source.paperId ? "Library PDF" : "Metadata only"}</small>
        </li>)}</ul>
        <button type="button" className="studio-button secondary" disabled={generating} onClick={onResearch}>Find more sources</button>
        <details className="studio-advanced"><summary>Research tools</summary>
          <div className="studio-stack">{tools.map(item => <button key={item} type="button" className="studio-button secondary"
            aria-pressed={tool === item} onClick={() => setTool(tool === item ? "" : item)}>{item}</button>)}</div>
        </details>
      </aside>
      <section className="studio-panel studio-editor-main studio-stack" aria-label="Manuscript">
        <label><span className="studio-visually-hidden">Paper title</span><input className="studio-paper-title" disabled={generating}
          placeholder="Untitled paper" value={project.title} onChange={event => update({ title: event.target.value })} /></label>
        <ManuscriptGenerator project={project} accountReady={accountReady} syncProject={syncProject} adoptServerCopy={adoptServerCopy}
          onRunChange={onRunChange} onResearch={onResearch} onReview={onReview} />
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
            return <section className="studio-document-section" id={"studio-section-" + section.id} key={section.id}>
              <h2>{section.title || "Untitled section"}</h2>
              {references && !section.body.trim() ? <p className="studio-muted">References are added automatically from the sources your manuscript uses.</p> :
                <SectionText value={section.body} readOnly={generating || references}
                  onFocus={() => { setFocused(section.id); setSelection(""); }}
                  onChange={value => edit(section.id, value)} onSelect={setSelection} />}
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
        <ResearchAssistant project={project} sectionId={focused} selection={selection} update={update} accountReady={accountReady}
          generating={generating} syncProject={syncProject} onResearch={onResearch} />
        {approved.length > 0 && <details className="studio-advanced"><summary>Source details</summary>
          {approved.map(source => <SourceCard key={source.id} source={source} />)}</details>}
      </aside>
    </div>
  </>;
}
