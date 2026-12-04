import { approveSource as approvePreparedSource } from "./academicDiscovery";
import { useCallback, useEffect, useRef, useState } from "react";
import { getLibraryPaper, getPaperStructure, uploadPaper, paperFileUrl, retryPublicationVerification, type Paper } from "../services/papersApi";
import { readinessSummary, sourceReadiness } from "./sourceReadiness";
import { createOutline, fullTextNote, fullTextReasons, paperTypes, studioLog, suggestedOutline, traceDescription, type Project, type Source } from "./model";
import StudioDiscovery from "./StudioDiscovery";
import ReferencePicker, { type ReferenceChoice } from "./ReferencePicker";
import { referencePlanFor, type ReferenceTopics, type ResearchDirection } from "./referenceDirections";
import LiteratureMatrix from "./LiteratureMatrix";
import { discoveryHandoff, recommendationSource, sameSource, stageReferenceSources } from "./academicDiscovery";
import { loadReferenceTopics, recoverStudioEvidence, understandTopic, type EvidenceRecovery, type RecordingOptions } from "./studioApi";
import { librarySource, SourceCard, SourceWorkspace } from "./StudioSources";
import { PreparationSummary, useResearchPreparation } from "./StudioPreparation";

type Update = (patch: Partial<Project>) => void;
export function TraceView({ project, update }: { project: Project; update?: Update }) {
  const headings = project.trace.filter(item => item.detected && item.name !== "Unlabeled text");
  return <div className="studio-stack">
    {project.reference && <div>
      <p><strong>{project.reference.title}</strong></p>
      {[project.reference.authors, project.reference.venue, project.reference.date].some(Boolean) &&
        <small>{[project.reference.authors, project.reference.venue, project.reference.date].filter(Boolean).join(" · ")}</small>}
    </div>}
    {project.referenceDiagnostics?.unreadable.length ? <p role="status">
      Some pages have no readable text. If the PDF is a scan, use a searchable copy to include those pages.
    </p> : project.tracePartial && <p role="status">CiteWise could only identify part of this paper’s structure.</p>}
    {!headings.length && <p>No reliable section headings were found. You can use the suggested outline for your own paper.</p>}
    {headings.length > 0 && <ul className="studio-structure-list">{headings.map(item => <li key={item.id} className={item.kind === "subheading" ? "studio-subheading" : undefined}>
      <strong>{item.name}</strong>{item.confidence === "likely" && <small> · Possible heading</small>}
      <p>{item.purpose}</p>
    </li>)}</ul>}
    {(project.trace.length > 0 || project.referenceDiagnostics) && <details className="studio-item">
      <summary>Advanced Template Trace</summary>
      <p>Section descriptions are inferred from the layout and headings.</p>
      {project.referenceDiagnostics && <dl className="studio-trace">
        <dt>Readable pages</dt><dd>{project.referenceDiagnostics.readable} of {project.referenceDiagnostics.pageCount}</dd>
        <dt>Two-column pages</dt><dd>{project.referenceDiagnostics.columns}</dd>
        {project.referenceDiagnostics.unreadable.length > 0 && <><dt>Pages without usable text</dt><dd>{project.referenceDiagnostics.unreadable.join(", ")}</dd></>}
        <dt>Layout classifications</dt><dd>{Object.entries(project.referenceDiagnostics.classifications).map(([kind, count]) => `${kind.replaceAll("_", " ")}: ${count}`).join(" · ") || "None"}</dd>
      </dl>}
      {project.trace.map(item => <details className="studio-item" key={item.id}>
        <summary>{item.name} <small>· {item.words} extracted words</small></summary>
        <dl className="studio-trace">
          <dt>Writing pattern</dt><dd>{item.pattern}</dd>
          <dt>Evidence to collect</dt><dd>{item.evidence}</dd>
          <dt>Adaptation</dt><dd>{item.adaptation}</dd>
          <dt>PDF excerpt {item.page > 0 && project.reference?.paperId && <a href={`${paperFileUrl(project.reference.paperId)}#page=${item.page}`} target="_blank" rel="noreferrer">Page {item.page}</a>}</dt>
          <dd><blockquote>{item.passage || "No excerpt was matched to this heading."}</blockquote></dd>
        </dl>
        {update && item.detected && <label className="studio-check"><input type="checkbox" checked={project.followed.includes(item.id)} onChange={event => update({
          followed: event.target.checked ? [...project.followed, item.id] : project.followed.filter(id => id !== item.id),
        })} /> Use this pattern in my outline</label>}
      </details>)}
    </details>}
  </div>;
}

export function Planner({ project, update, full = false }: { project: Project; update: Update; full?: boolean }) {
  const fields = [
    ["problem", "Research problem", "What is unknown or unresolved?"],
    ["objectives", "Objectives", "What do you want to establish?"],
    ["assumptions", "Assumptions", "What are you taking as given?"],
    ["unknowns", "Unknowns", "What evidence or decisions are still needed?"],
  ] as const;
  return <div className="studio-stack">
    {full && <div className="studio-pair"><label>Research topic<input value={project.topic} onChange={event => update({ topic: event.target.value })} /></label><label>Original contribution<input value={project.contribution} onChange={event => update({ contribution: event.target.value })} /></label></div>}
    <label>Research domain <small>(optional)</small><input maxLength={150} value={project.domain ?? ""} onChange={event => update({ domain: event.target.value })} placeholder="Field or discipline" /></label>
    <label>Research questions<textarea value={project.researchQuestions ?? ""} maxLength={4000} onChange={event => update({ researchQuestions: event.target.value })} /></label>
    <label>Research direction<textarea value={project.direction ?? ""} maxLength={4000} onChange={event => update({ direction: event.target.value })} placeholder="Record the approach or scope you intend to follow." /></label>
    {!full && <small>CiteWise sends search keywords derived from this plan to academic indexes. Keep confidential details out of the planner.</small>}
    <div className="studio-pair">{fields.map(([key, label, placeholder]) => <label key={key}>{label}<textarea maxLength={4000} placeholder={placeholder} value={project[key]} onChange={event => update({ [key]: event.target.value })} /></label>)}</div>
    {full && <div className="studio-pair">
      <label>Writing decisions<textarea value={project.decisions} onChange={event => update({ decisions: event.target.value })} /></label>
      <label>Findings recorded by you<textarea value={project.findings} onChange={event => update({ findings: event.target.value })} /></label>
    </div>}
  </div>;
}
export function Gaps({ project, update }: { project: Project; update: Update }) {
  const [description, setDescription] = useState("");
  const [sourceId, setSourceId] = useState("");
  const handoff = discoveryHandoff(project);
  return <div className="studio-stack">
    {handoff.sources.length > 0 && <details className="studio-item" open>
      <summary>Compare approved sources</summary>
      <p>These signals come from titles and available abstracts. Check the original papers before drawing conclusions about their methods or findings.</p>
      {handoff.themes.length > 0 && <p>Recurring method terms · {handoff.themes.map(([theme, count]) => `${theme} (${count} papers)`).join(", ")}</p>}
      {handoff.flaggedAbstracts.length > 0 && <p>Abstracts that mention mixed or conflicting evidence · {handoff.flaggedAbstracts.map(source => source.title).join(" · ")}. Check which evidence the authors are referring to.</p>}
      {handoff.withoutAbstract > 0 && <p>{handoff.withoutAbstract} approved {handoff.withoutAbstract === 1 ? "source has" : "sources have"} no abstract in CiteWise. Open the publication to check coverage.</p>}
      {handoff.sources.map(source => <details key={source.id} className="studio-item">
        <summary>{source.title}</summary>
        {Boolean(source.methods?.length) && <small>Method terms mentioned · {source.methods?.join(", ")}</small>}
        {source.abstract && <p>{source.abstract}</p>}
        <SourceCard source={source} />
      </details>)}
      <label>Comparison and possible disagreements<textarea value={project.comparison} onChange={event => update({ comparison: event.target.value })} placeholder="Record what the sources investigated, how their methods differed, and what you still need to check." /></label>
    </details>}
    {handoff.sources.length > 0 && <details className="studio-item">
      <summary>Literature matrix notes</summary>
      <LiteratureMatrix project={project} update={update} />
    </details>}
    <label>Potential research gap<textarea value={description} onChange={event => setDescription(event.target.value)} /></label>
    <label>Supporting source<select value={sourceId} onChange={event => setSourceId(event.target.value)}>
      <option value="">No evidence recorded</option>
      {project.candidates.filter(source => project.approved.includes(source.id)).map(source => <option value={source.id} key={source.id}>{source.title}</option>)}
    </select></label>
    <div className="studio-actions">
      <button type="button" className="studio-button secondary" disabled={!description.trim()} onClick={() => {
        update({ gaps: [...project.gaps, { id: crypto.randomUUID(), description: description.trim(), sourceId, kind: "Observation" }] });
        setDescription("");
        setSourceId("");
      }}>Record gap</button>
    </div>
    {project.gaps.map(gap => <article className="studio-item" key={gap.id}>
      <small>{gap.kind !== "Observation" ? "Suggested question · unverified" :
        project.approved.includes(gap.sourceId) ? "Evidence linked by you" : "Observation · no approved evidence linked"}</small>
      <p>{gap.description}</p>
      {project.approved.includes(gap.sourceId) && <small>{project.candidates.find(source => source.id === gap.sourceId)?.title}</small>}
      <button className="studio-button secondary" type="button" onClick={() => update({ gaps: project.gaps.filter(item => item.id !== gap.id) })}>Remove gap</button>
    </article>)}
  </div>;
}

export function Outline({ project, update }: { project: Project; update: Update }) {
  function addSection() {
    update({ sections: [...project.sections, { id: crypto.randomUUID(), title: "", body: "" }] });
  }
  const { sources } = discoveryHandoff(project);
  return <div className="studio-stack">
    {project.mode === "new" && sources.length > 0 && <details className="studio-item">
      <summary>Research context for your outline</summary>
      <p>{sources.length} approved {sources.length === 1 ? "source" : "sources"}</p>
      {project.comparison && <p>{project.comparison}</p>}
      {project.gaps.length > 0 && <ul>{project.gaps.map(gap => <li key={gap.id}>{gap.description}</li>)}</ul>}
      {sources.map(source => <SourceCard key={source.id} source={source} />)}
    </details>}
    <div className="studio-actions">
      <button className="studio-button secondary" type="button" onClick={() => {
        const proposed = createOutline(project);
        const existing = project.sections;
        const additions = proposed.filter(section => !existing.some(item => item.id === section.id));
        update({ sections: existing.length ? [...existing, ...additions] : proposed });
        studioLog("outline creation", "success", project.id, crypto.randomUUID(), { sections_added: additions.length });
      }}>{project.sections.length ? "Add missing suggested sections" : "Generate outline"}</button>
      <button type="button" className="studio-button secondary" onClick={addSection}>Add section</button>
    </div>
    {!project.sections.length && <ol>{suggestedOutline(project).map(title => <li key={title}>{title}</li>)}</ol>}
    {project.sections.map((section, index) => <div className="studio-actions" key={section.id}>
      <label className="studio-grow">Section {index + 1}<input value={section.title} onChange={event => update({
        sections: project.sections.map(item => item.id === section.id ? { ...item, title: event.target.value } : item),
      })} /></label>
      <button type="button" className="studio-button secondary" aria-label={`Move section ${index + 1} up`} disabled={index === 0} onClick={() => {
        const sections = [...project.sections];
        [sections[index - 1], sections[index]] = [sections[index], sections[index - 1]];
        update({ sections });
      }}>↑</button>
      <button type="button" className="studio-button secondary" aria-label={`Remove section ${index + 1}`} disabled={Boolean(section.body)} onClick={() => update({
        sections: project.sections.filter(item => item.id !== section.id),
      })}>Remove</button>
    </div>)}
  </div>;
}


export function StudioResearch({ project, update, papers, libraryState, onWrite, accountReady, syncProject, refreshLibrary, preparedPublications, missingPrepared = [], reviewSourceId }: {
  project: Project; update: Update; papers: Paper[]; libraryState: string; onWrite: (patch?: Partial<Project>) => void; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>; refreshLibrary?: () => void; preparedPublications?: Paper[]; missingPrepared?: Source[]; reviewSourceId?: string;
}) {
  const research = useResearchPreparation({ project, update, papers, libraryState, accountReady, syncProject });
  const [recoveringEvidence, setRecoveringEvidence] = useState(false);
  const [recheck, setRecheck] = useState<Record<string, string>>({});
  const pending = project.candidates.filter(source =>
    project.pendingReferenceSources?.includes(source.id) && !project.approved.includes(source.id) &&
    !project.rejectedSources?.includes(source.id));
  const [selection, setSelection] = useState<string[]>([]);
  const sourceToReview = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!reviewSourceId) return;
    sourceToReview.current?.focus({ preventScroll: true });
    sourceToReview.current?.scrollIntoView({ block: "center", behavior: "instant" });
  }, [reviewSourceId]);

  const recording = import.meta.env.MODE === "recording";
  const publicationPapers = preparedPublications ? [...papers, ...preparedPublications] : papers;
  const rows = sourceReadiness(project, publicationPapers, recording);
  const summary = readinessSummary(rows, project.candidates.length);
  const matrixRows = Object.keys(research.preparation?.matrix?.notes ?? project.literatureReview?.notes ?? {}).length;
  const outline = research.preparation?.outline ?? [];
  // Publication checks run in the background after a PDF is stored; refresh the Library view until they settle.
  useEffect(() => {
    if (recording || !refreshLibrary || !summary.checking) return;
    const timer = window.setInterval(refreshLibrary, 8000);
    return () => window.clearInterval(timer);
  }, [recording, refreshLibrary, summary.checking]);
  const steps = [
    { label: "Finding relevant research papers", done: summary.approved > 0,
      detail: summary.approved ? `${summary.discovered} found · ${summary.approved} approved` : "Review the recommended sources below" },
    { label: "Retrieving and verifying sources", done: summary.indexed > 0 && !research.acquiring && !summary.checking,
      detail: research.acquiring ? "Retrieving open-access full text…" : summary.approved
        ? `${summary.retrieved} full texts retrieved · ${summary.indexed} indexed · ${summary.verified} publication${summary.verified === 1 ? "" : "s"} verified${summary.checking ? ` · ${summary.checking} being checked` : ""}`
        : "Waiting for sources" },
    { label: "Analyzing literature and evidence", done: matrixRows > 0, detail: research.preparing ? "Comparing studies and finding gaps…" :
      matrixRows ? `${matrixRows} papers compared · ${research.preparation?.opportunities.length ?? 0} possible gaps` : "Waiting for evidence" },
    { label: "Preparing the research outline", done: outline.length > 0, detail: research.preparing ? "Creating your outline…" : outline.length ? `${outline.length} sections planned` : "Waiting for evidence" },
  ];
  const ready = Boolean(research.preparation && !research.stale && (outline.length || research.preparation.plan)) &&
    missingPrepared.length === 0;
  function approveMissingPrepared() {
    const next = missingPrepared.reduce((draft, source) => ({ ...draft, ...approvePreparedSource(draft, source) }), project);
    update({ candidates: next.candidates, approved: next.approved, rejectedSources: next.rejectedSources });
  }
  return <div className="studio-stack">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow"><h2>Research</h2><p>{project.topic}</p></div>
      <button className="studio-button" type="button" disabled={!ready || research.acquiring || recoveringEvidence}
        onClick={() => research.apply(undefined, onWrite)}>Approve and open manuscript</button>
    </div>
    <ol className="studio-checklist" aria-label="Research progress">{steps.map(step => <li key={step.label} data-done={step.done || undefined}>
      <strong>{step.label}</strong><small>{step.detail}</small></li>)}</ol>
    {recording && missingPrepared.length > 0 && summary.approved > 0 &&
      <section className="studio-item studio-stack" aria-label="Required prepared sources">
        <h3>Required prepared sources</h3>
        <ul>{missingPrepared.map(source => <li key={source.id}>{source.title}</li>)}</ul>
        <div><button className="studio-button" type="button" onClick={approveMissingPrepared}>Approve remaining prepared sources</button></div>
      </section>}
    {!summary.approved && <StudioDiscovery project={project} update={update} papers={papers} />}
    {summary.approved > 0 && <section className="studio-item studio-stack" aria-label="Sources">
      <div className="studio-actions"><h3 className="studio-grow">Sources</h3>
        <small>{summary.ready} of {summary.approved} ready for writing</small></div>
      <ul className="studio-source-readiness">{rows.map(row => <li key={row.source.id}>
        <div className="studio-grow" ref={row.source.id === reviewSourceId ? sourceToReview : undefined}
          tabIndex={row.source.id === reviewSourceId ? -1 : undefined}><strong>{row.source.title}</strong>
          {[row.source.authors, row.source.date.match(/\d{4}/)?.[0], row.source.venue, row.source.doi && `DOI ${row.source.doi}`].some(Boolean) &&
            <small>{[row.source.authors, row.source.date.match(/\d{4}/)?.[0], row.source.venue, row.source.doi && `DOI ${row.source.doi}`].filter(Boolean).join(" · ")}</small>}
          <ol className="studio-source-states" aria-label="Source status">
            <li data-done="true">Found</li>
            <li data-done={row.retrieved || undefined}>Full text retrieved</li>
            <li data-done={row.indexed || undefined}>Indexed</li>
            <li data-done={row.identity === "verified" || undefined} data-problem={row.identity === "unverified" || row.identity === "conflicting" || undefined}>
              Publication verified</li>
            <li data-done={row.ready || undefined}>Ready for writing</li>
          </ol>
          {(row.identity !== "verified" || !row.indexed) && <small>{!row.retrieved && row.source.fullTextStatus === "full_text_unavailable"
            ? fullTextNote(row.source) || "Full text is not accessible." : row.identityReason}{recheck[row.source.id] ? ` · ${recheck[row.source.id]}` : ""}</small>}
        </div>
        {!recording && row.indexed && (row.identity === "unverified" || row.identity === "conflicting") && row.source.paperId &&
          <button type="button" className="studio-button secondary" disabled={Boolean(recheck[row.source.id])} onClick={() =>
            void retryPublicationVerification(row.source.paperId!).then(() => {
              setRecheck(current => ({ ...current, [row.source.id]: "Check started" }));
              refreshLibrary?.();
            }).catch((failure: unknown) => setRecheck(current => ({ ...current,
              [row.source.id]: failure instanceof Error ? failure.message : "Re-check is unavailable." })))}>Check again</button>}
        {(row.nextStep === "Replace with an accessible source" || row.nextStep === "Re-check or replace") &&
          <button type="button" className="studio-button secondary" onClick={() => update({
            approved: project.approved.filter(id => id !== row.source.id),
            rejectedSources: [...(project.rejectedSources ?? []), row.source.id] })}>Remove</button>}
      </li>)}</ul>
      {summary.attention.length > 0 && <p className="studio-note">{summary.attention.length} indexed source{summary.attention.length === 1 ? " has" : "s have"} publication
        details CiteWise could not confirm. You can still write with {summary.attention.length === 1 ? "it" : "them"}, but final export stays blocked while
        {summary.attention.length === 1 ? " it is" : " they are"} cited. {recording ? "You can remove these sources or find a prepared alternative." :
          `Check again, or remove ${summary.attention.length === 1 ? "it" : "them"} and find an accessible alternative.`}</p>}
    </section>}
    {summary.approved > 0 && <EvidencePanel project={project} update={update} indexed={summary.indexed}
      accountReady={accountReady} syncProject={syncProject} retrieving={research.acquiring}
      onRecovering={setRecoveringEvidence} />}
    {research.processingError && <div role="alert"><p>{research.processingError}</p>
      <button type="button" className="studio-button secondary" onClick={research.retryImport}>Retry full-text retrieval</button></div>}
    {pending.length > 0 && <section className="studio-item studio-stack" aria-label="Review suggested references">
      <div className="studio-actions"><h3 className="studio-grow">References to review</h3>
        <button type="button" className="studio-button secondary" onClick={() => {
          const chosen = selection.length ? pending.filter(source => selection.includes(source.id)) : pending;
          update({ approved: [...project.approved, ...chosen.map(source => source.id)] });
          setSelection([]);
        }}>{selection.length ? `Approve ${selection.length} selected` : `Approve all ${pending.length}`}</button></div>
      {pending.map(source => <div key={source.id} ref={source.id === reviewSourceId ? sourceToReview : undefined}
        tabIndex={source.id === reviewSourceId ? -1 : undefined}><SourceCard source={source}>
        <label className="studio-check"><input type="checkbox" checked={selection.includes(source.id)}
          aria-label={`Select ${source.title}`} onChange={event => setSelection(current => event.target.checked
            ? [...current, source.id] : current.filter(id => id !== source.id))} /> Select</label>
        <button type="button" className="studio-button secondary" onClick={() =>
          update({ rejectedSources: [...(project.rejectedSources ?? []), source.id] })}>Remove</button>
      </SourceCard></div>)}
    </section>}
    <details className="studio-item studio-tools"><summary>Research tools</summary>
      <div className="studio-stack">
        <PreparationSummary {...research} onWrite={onWrite} />
        {summary.approved > 0 && <details><summary>Find and add more sources · literature matrix</summary>
          <StudioDiscovery project={project} update={update} papers={papers} /></details>}
        {project.reference && <details><summary>Reference paper structure</summary><TraceView project={project} update={update} /></details>}
        <details><summary>Research notes and gaps</summary><Gaps project={project} update={update} /></details>
        <details><summary>Customize outline</summary><Outline project={project} update={update} /></details>
      </div>
    </details>
  </div>;
}

/** A configurable starting target for indexed full texts: broad reviews need more than focused papers. */
export function evidenceTarget(paperType: string) {
  return /review/i.test(paperType || "Review") ? 8 : 5;
}

function EvidencePanel({ project, update, indexed, accountReady, syncProject, retrieving, onRecovering }: {
  project: Project; update: Update; indexed: number; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  retrieving: boolean;
  onRecovering: (running: boolean) => void;
}) {
  const latest = useRef(project);
  latest.current = project;
  const target = evidenceTarget(project.paperType);
  const recording = import.meta.env.MODE === "recording";
  const recoveryKey = (source: Project) => JSON.stringify([source.topic, source.paperType,
    [...source.approved].sort(), [...(source.rejectedSources ?? [])].sort()]);
  const completed = recording && project.recordingRecovery?.key === recoveryKey(project) ? project.recordingRecovery.result : undefined;
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [liveResult, setResult] = useState<EvidenceRecovery>();
  const result = recording ? completed : liveResult;
  const inFlight = useRef(false);
  const approvedPending = project.candidates.some(source => project.approved.includes(source.id) &&
    source.fullTextGrant && !source.paperId && !source.fullTextStatus);
  const recover = useCallback(async (checkQuestionCoverage = false) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setRunning(true);
    onRecovering(true);
    setError("");
    try {
      const version = await syncProject(latest.current);
      const response = await recoverStudioEvidence(latest.current.id, version, target, checkQuestionCoverage);
      const current = latest.current;
      let candidates = [...current.candidates];
      const approved = new Set(current.approved);
      for (const source of response.sources) {
        const existing = candidates.find(row => sameSource(row, source));
        if (existing) {
          if (!recording || current.rejectedSources?.includes(existing.id)) continue;
          candidates = candidates.map(row => row.id === existing.id ? { ...row, ...source, id: existing.id } : row);
          approved.add(existing.id);
        } else {
          candidates.push(source);
          approved.add(source.id);
        }
      }
      if (recording || approved.size !== current.approved.length) {
        const next = { ...current, candidates, approved: [...approved] };
        update({ candidates, approved: next.approved,
          ...(recording && { recordingRecovery: { key: recoveryKey(next), result: response } }) });
      }
      setResult(response);
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Evidence search didn’t finish. Try again.");
    } finally {
      inFlight.current = false;
      setRunning(false);
      onRecovering(false);
    }
  }, [onRecovering, recording, syncProject, target, update]);
  const autoAttempted = useRef(false);
  useEffect(() => {
    if (!project.autoRecoverEvidence || !accountReady || approvedPending || retrieving ||
        autoAttempted.current) return;
    if (recording) {
      if (completed || indexed >= target) return;
      autoAttempted.current = true;
      void recover(true);
      return;
    }
    const key = `citewise:recovery:${project.id}`;
    try {
      if (sessionStorage.getItem(key)) return;
      sessionStorage.setItem(key, "attempted");
    } catch { /* Use the in-memory guard when browser storage is unavailable. */ }
    autoAttempted.current = true;
    void recover(true);
  }, [accountReady, approvedPending, completed, indexed, project.autoRecoverEvidence, project.id, recording, recover, retrieving, target]);
  const coverage = result?.coverage ?? [];
  return <section className="studio-item studio-stack" aria-label="Evidence">
    <div className="studio-actions"><div className="studio-grow"><h3>Evidence</h3>
      <p>{indexed >= target ? `${indexed} full-text sources indexed (target ${target})` : `${indexed} of ${target} full-text sources indexed`}{indexed >= target ? ". Enough to start writing." :
        indexed < 3 ? ". The manuscript would be limited to this evidence." : "."}</p></div>
      {(recording || indexed < target) && <button type="button" className="studio-button" disabled={running || retrieving || !accountReady}
        onClick={() => void recover()}>
        {running ? "Searching…" : "Find more accessible sources"}</button>}</div>
    <label className="studio-check"><input type="checkbox" checked={Boolean(project.autoRecoverEvidence)}
      onChange={event => update({ autoRecoverEvidence: event.target.checked })} />
      Automatically find and approve relevant open-access sources when coverage is low</label>
    {retrieving && !running && <p role="status">Retrieving full text for approved sources…</p>}
    {running && <p role="status">{recording ? "Checking prepared open-access sources…" :
      "Searching further results and your research questions, then retrieving relevant open-access full text. This can take a few minutes."}</p>}
    {error && <p role="alert">{error}</p>}
    {result && recording && <p role="status">{result.sources.length
      ? `Added ${result.sources.length} prepared indexed ${result.sources.length === 1 ? "source" : "sources"}.${result.met_target ? " The indexed source target is met." : ""}`
      : "No more sources are available for this research topic."}</p>}
    {result && !recording && <p role="status">{result.sources.length ? `Added ${result.sources.length} indexed ${result.sources.length === 1 ? "source" : "sources"}. ` :
      result.attempts.length ? "No additional accessible sources were found. " : "Evidence check complete. "}
      {result.met_target ? "The indexed source target is met." :
      "The target was not reached within the search budget. You can continue with a limited draft, or add PDFs you can access in Library."}</p>}
    {coverage.length > 0 && <ul className="studio-coverage" aria-label="Evidence coverage by research question">
      {coverage.map(row => <li key={row.question} data-status={row.status}><span>{{ covered: "Covered", limited: "Limited", missing: "Missing" }[row.status]}</span>
        {" "}{row.question} <small>({row.sources.length} {row.sources.length === 1 ? "source" : "sources"})</small></li>)}</ul>}
    {result && result.attempts.length > 0 && <details><summary>Retrieval details ({result.attempts.length} attempts)</summary><ul>
      {result.attempts.map((attempt, index) => <li key={index}>{attempt.title} · {attempt.status === "evidence_indexed" ? "indexed" :
        fullTextReasons[attempt.reason ?? ""] ?? attempt.status.replaceAll("_", " ")}</li>)}</ul></details>}
  </section>;
}

function StudioPlanFields({ project, update }: { project: Project; update: Update }) {
  return <div className="studio-stack">
    <Planner project={project} update={update} />
    <label>Search keywords<input value={(project.keywords ?? []).join("; ")} onChange={event => update({
      keywords: event.target.value.split(";").map(value => value.trim()).filter(Boolean).slice(0, 8) })} /></label>
    <label>Original contribution<textarea value={project.contribution} onChange={event => update({ contribution: event.target.value })} /></label>
    <label>Paper type<select value={project.paperType} onChange={event => update({ paperType: event.target.value })}>{paperTypes.map(type => <option key={type}>{type}</option>)}</select></label>
  </div>;
}

/** The research brief: one persisted plan shown as a readable summary, editable on request. */
export function ResearchBrief({ project, update, onContinue, busy }: {
  project: Project; update: Update; onContinue: () => void; busy?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const rows: [string, string | undefined][] = [
    ["Research topic", project.topic], ["Research domain", project.domain], ["Paper type", project.paperType],
    ["Research problem", project.problem], ["Main objective", project.objectives],
    ["Research questions", project.researchQuestions], ["Proposed direction", project.direction],
  ];
  const downstream = project.approved.length > 0 || project.sections.some(section => section.body.trim());
  return <section className="studio-brief" aria-label="Research brief">
    <div className="studio-actions"><h3 className="studio-grow">Research brief</h3>
      <button type="button" className="studio-button secondary" aria-expanded={editing} onClick={() => setEditing(!editing)}>
        {editing ? "Done editing" : "Edit research direction"}</button>
      <button type="button" className="studio-button" disabled={busy} onClick={onContinue}>Continue to research</button>
    </div>
    {!editing ? <dl>{rows.filter(([, value]) => value?.trim()).map(([label, value]) => <div key={label} style={{ display: "contents" }}>
      <dt>{label}</dt><dd>{value}</dd></div>)}</dl> : <div className="studio-stack">
      {downstream && <p className="studio-note">Changes update your plan and outline suggestions. Approved sources and manuscript text are kept;
        Research refreshes only its preparation.</p>}
      <label>Research topic<input value={project.topic} maxLength={300} onChange={event => update({ topic: event.target.value })} /></label>
      <div className="studio-pair">
        <label>Research domain<input maxLength={150} value={project.domain ?? ""} onChange={event => update({ domain: event.target.value })} /></label>
        <label>Paper type<select value={project.paperType} onChange={event => update({ paperType: event.target.value })}>
          {paperTypes.map(type => <option key={type}>{type}</option>)}</select></label>
      </div>
      <label>Research problem<textarea maxLength={4000} value={project.problem} onChange={event => update({ problem: event.target.value })} /></label>
      <label>Main objective<textarea maxLength={4000} value={project.objectives} onChange={event => update({ objectives: event.target.value })} /></label>
      <label>Research questions<textarea maxLength={4000} value={project.researchQuestions ?? ""} onChange={event => update({ researchQuestions: event.target.value })} /></label>
      <label>Proposed direction<textarea maxLength={4000} value={project.direction ?? ""} onChange={event => update({ direction: event.target.value })} /></label>
      <details className="studio-advanced"><summary>Advanced settings</summary><div className="studio-stack">
        <div className="studio-pair">
          <label>Assumptions<textarea maxLength={4000} value={project.assumptions} onChange={event => update({ assumptions: event.target.value })} /></label>
          <label>Unknowns<textarea maxLength={4000} value={project.unknowns} onChange={event => update({ unknowns: event.target.value })} /></label>
        </div>
        <label>Search keywords<input value={(project.keywords ?? []).join("; ")} onChange={event => update({
          keywords: event.target.value.split(";").map(value => value.trim()).filter(Boolean).slice(0, 8) })} /></label>
        <label>Scope<textarea maxLength={4000} value={project.scope ?? ""} onChange={event => update({ scope: event.target.value })} /></label>
        <label>Potential contribution<textarea maxLength={4000} value={project.contribution} onChange={event => update({ contribution: event.target.value })} /></label>
        <small>CiteWise sends search keywords derived from this plan to academic indexes. Keep confidential details out of the plan.</small>
      </div></details>
    </div>}
  </section>;
}

export default function StudioWizard({ project, update, papers, libraryState, refresh, pendingReference, recordingOptions, onResearch, accountReady, syncProject }: {
  project: Project; update: Update; papers: Paper[]; libraryState: string; refresh: () => void;
  pendingReference: string; recordingOptions?: RecordingOptions; onResearch: (patch?: Partial<Project>) => void;
  accountReady: boolean; syncProject: (project: Project) => Promise<number>;
}) {
  const [understanding, setUnderstanding] = useState(false);
  const [understandError, setUnderstandError] = useState("");
  const [pendingId, setPendingId] = useState(project.reference?.paperId || pendingReference);
  const [busy, setBusy] = useState(false);
  const [referenceMessage, setReferenceMessage] = useState("");
  const [fallback, setFallback] = useState<Partial<Project>>();
  const [retryChoice, setRetryChoice] = useState<ReferenceChoice>();
  const loading = useRef(false);
  const mounted = useRef(false);
  const similar = project.mode === "similar";
  const initialId = similar && !project.reference ? pendingReference : "";
  const available = similar && project.reference && (!pendingId || pendingId === project.reference.paperId) &&
    (!referenceMessage || !retryChoice) && !busy ? project.reference : null;
  const paperIdForTopics = available?.paperId;
  const [topicsState, setTopicsState] = useState<{ paperId: string; result?: ReferenceTopics; error?: string }>();
  const [topicRetry, setTopicRetry] = useState(0);
  const suggestions = topicsState?.paperId === paperIdForTopics ? topicsState?.result : undefined;
  const topicsError = topicsState?.paperId === paperIdForTopics ? topicsState?.error : undefined;
  useEffect(() => {
    if (!paperIdForTopics) return;
    let active = true;
    setTopicsState({ paperId: paperIdForTopics });
    const operation = crypto.randomUUID();
    studioLog("REFERENCE TOPICS", "started", project.id, operation);
    void loadReferenceTopics(project.id, paperIdForTopics).then(result => {
      if (!active) return;
      if (!Array.isArray(result?.directions) || !Array.isArray(result.literature)) throw new Error("CiteWise could not read the recommendations.");
      setTopicsState({ paperId: paperIdForTopics, result });
      studioLog("REFERENCE TOPICS", "complete", project.id, operation, { directions: result.directions.length, literature: result.literature_count });
    }).catch(error => {
      if (!active) return;
      setTopicsState({ paperId: paperIdForTopics, error: error instanceof Error ? error.message : "Could not prepare research topics." });
      studioLog("REFERENCE TOPICS", "failed", project.id, operation);
    });
    return () => { active = false; };
  }, [paperIdForTopics, project.id, topicRetry]);
  const projectRef = useRef(project);
  projectRef.current = project;

  function setReference(patch: Partial<Project>) {
    const latest = projectRef.current;
    if (!patch.reference) return;
    const incoming = patch.reference;
    const prior = latest.candidates.find(source => sameSource(source, incoming));
    const reference = prior ? { ...prior, ...incoming, id: prior.id } : incoming;
    const candidates = prior
      ? latest.candidates.map(source => source.id === prior.id ? reference : source)
      : [...latest.candidates, reference];
    update({ ...patch, reference, candidates });
  }

  async function analyze(choice: ReferenceChoice) {
    if (loading.current) return;
    loading.current = true;
    setBusy(true);
    setReferenceMessage("");
    setFallback(undefined);
    setRetryChoice(choice);
    const request = crypto.randomUUID();
    if (choice.type === "library") setPendingId(choice.id);
    else setPendingId("");
    studioLog("PDF STRUCTURE", "started", project.id, request);
    try {
      const paperId = choice.type === "upload" ? (await uploadPaper(choice.file, request)).paper.id : choice.id;
      if (!mounted.current) return;
      setPendingId(paperId);
      setRetryChoice({ type: "library", id: paperId });
      if (choice.type === "upload") refresh();
      // Both entry points resolve the same owned Library record and inspect its original PDF.
      const detail = await getLibraryPaper(paperId, undefined, request);
      if (!mounted.current) return;
      if (!["ready", "needs_review"].includes(detail.paper.status)) {
        setReferenceMessage(detail.paper.status === "processing" ? "This PDF is still processing. Try again when it’s ready." : "This PDF is unavailable as a reference. Choose another paper.");
        studioLog("PDF STRUCTURE", "unavailable", project.id, request);
        return;
      }
      const entry = librarySource(detail.paper);
      const reference = {
        ...entry, title: detail.paper.publication_identity?.title || detail.extracted_metadata?.title || entry.title,
        authors: entry.authors || detail.extracted_metadata?.authors?.join(", ") || "",
        date: entry.date || detail.extracted_metadata?.year?.toString() || "",
        venue: entry.venue || detail.extracted_metadata?.venue || undefined,
        abstract: entry.abstract || detail.extracted_metadata?.abstract || undefined,
      };
      setFallback({ reference, trace: [], tracePartial: true, followed: [], referenceDiagnostics: undefined });
      const structure = await getPaperStructure(paperId, request);
      if (!mounted.current) return;
      const trace = structure.sections.map(item => ({
        id: item.id, name: item.name, page: item.page, passage: item.excerpt, words: item.words, detected: true,
        kind: item.kind, confidence: item.confidence, ...traceDescription(item.name),
      }));
      const previous = projectRef.current;
      const oldHeadings = previous.reference?.paperId === paperId
        ? new Set(previous.trace.filter(item => previous.followed.includes(item.id)).map(item => item.name)) : new Set<string>();
      setReference({
        reference: { ...reference, title: reference.title === detail.paper.filename ? structure.title || reference.title : reference.title },
        trace, tracePartial: structure.partial,
        followed: trace.filter(item => oldHeadings.has(item.name)).map(item => item.id),
        referenceDiagnostics: { pageCount: structure.page_count, readable: structure.readable_pages,
          unreadable: structure.unreadable_pages, columns: structure.diagnostics.multi_column_pages,
          truncated: structure.diagnostics.truncated, classifications: structure.diagnostics.classifications },
      });
      setPendingId("");
      setRetryChoice(undefined);
      setFallback(undefined);
      studioLog("PDF STRUCTURE", "success", project.id, request, { sections: trace.length, readable_pages: structure.readable_pages });
    } catch (error) {
      studioLog("PDF STRUCTURE", "failed", project.id, request);
      if (mounted.current) setReferenceMessage(error instanceof Error ? error.message : "CiteWise couldn’t read this PDF. Try again.");
    } finally {
      loading.current = false;
      if (mounted.current) setBusy(false);
    }
  }

  const analyzeRef = useRef(analyze);
  analyzeRef.current = analyze;
  const openedReference = useRef("");
  useEffect(() => {
    mounted.current = true;
    if (initialId && openedReference.current !== initialId) {
      openedReference.current = initialId;
      void analyzeRef.current({ type: "library", id: initialId });
    }
    return () => { mounted.current = false; };
  }, [initialId]);

  async function analyzeTopic(): Promise<Partial<Project>> {
    // One model call fills the plan; fields the author already wrote are kept.
    if (!accountReady) return {};
    setUnderstanding(true);
    setUnderstandError("");
    try {
      const latest = projectRef.current;
      const { plan } = await understandTopic(latest.id, await syncProject(latest));
      const keep = (field: keyof Project) => typeof latest[field] === "string" && (latest[field] as string).trim();
      const patch: Partial<Project> = { keywords: plan.keywords, scope: plan.scope };
      for (const field of ["domain", "problem", "objectives", "researchQuestions", "direction"] as const) {
        if (!keep(field) && plan[field]) patch[field] = plan[field];
      }
      if (!latest.sections.length && plan.paperType) patch.paperType = plan.paperType;
      studioLog("TOPIC ANALYSIS", "complete", latest.id, crypto.randomUUID());
      return patch;
    } catch (error) {
      setUnderstandError(error instanceof Error ? error.message : "Topic analysis is unavailable.");
      return {};
    } finally {
      if (mounted.current) setUnderstanding(false);
    }
  }

  async function start() {
    if (project.topic.trim().length < 2 || busy || understanding || (similar && !available)) return;
    const understood = await analyzeTopic();
    // The analysis is saved as the project's single research plan and shown as a brief; the author continues from there.
    update({ ...understood, ...(available ? {
      ...referencePlanFor(project, available),
      ...stageReferenceSources(project, available, suggestions?.literature ?? []),
    } : {}), briefTopic: project.topic });
  }

  // The brief appears once the topic has been analysed (or a plan already exists), so the author can continue in one step.
  const briefShown = Boolean(project.topic.trim() && !understanding && (project.briefTopic === project.topic
    || (project.objectives.trim() && project.stage !== "Understand") || (project.objectives.trim() && project.researchQuestions?.trim())));

  function chooseTopic(idea: ResearchDirection) {
    if (!available) return;
    studioLog("REFERENCE TOPIC SELECTED", "complete", project.id, crypto.randomUUID(), { source_count: idea.sources.length });
    const selected = { ...project, topic: idea.topic };
    const patch = referencePlanFor(selected, available, idea);
    update({ ...patch, ...stageReferenceSources(project, available, idea.sources),
      topic: idea.topic, title: !project.title || project.title === project.planningTopic ? idea.topic : project.title });
    // Analyse once the chosen topic is saved, so the brief describes this direction rather than the previous topic.
    pendingDirection.current = idea;
  }

  const pendingPreparedTopic = useRef("");
  useEffect(() => {
    if (!pendingPreparedTopic.current || project.topic !== pendingPreparedTopic.current || !accountReady || understanding) return;
    pendingPreparedTopic.current = "";
    void start();
  // The prepared topic is saved before analysis so sync and replay use the selected brief.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountReady, project.topic, understanding]);

  const pendingDirection = useRef<ResearchDirection | undefined>(undefined);
  useEffect(() => {
    const idea = pendingDirection.current;
    if (!idea || project.topic !== idea.topic || understanding) return;
    pendingDirection.current = undefined;
    void analyzeTopic().then(understood => {
      // The analysis fills only what the chosen direction left open; the direction's own paper type is kept.
      const { paperType: _ignored, ...rest } = understood;
      update({ ...rest, ...(idea.paperType || !_ignored ? {} : { paperType: _ignored }), briefTopic: idea.topic });
    });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project.topic]);

  return <section className="studio-panel studio-stack studio-understand">
    <h2>{similar ? "Start with a reference" : "What would you like to research?"}</h2>
    {similar && <>
      <ReferencePicker papers={papers} reference={project.reference} pendingId={pendingId} busy={busy}
        libraryState={libraryState} refresh={refresh} suggestedPapers={recordingOptions?.references} onChoose={choice => { void analyze(choice); }} />
      {busy && <p role="status">Reading your reference PDF…</p>}
      {referenceMessage && <p role="alert">{referenceMessage}</p>}
      {(retryChoice || fallback) && !busy && <div className="studio-actions">
        {retryChoice && <button type="button" className="studio-button secondary" onClick={() => void analyze(retryChoice)}>Try again</button>}
        {referenceMessage && project.reference && pendingId !== project.reference.paperId && <button type="button" className="studio-button secondary" onClick={() => {
          setReferenceMessage("");
          setPendingId("");
          setRetryChoice(undefined);
          setFallback(undefined);
        }}>Keep current reference</button>}
        {fallback && <button type="button" className="studio-button secondary" onClick={() => {
          setReference(fallback);
          setReferenceMessage("");
          setPendingId("");
          setRetryChoice(undefined);
          setFallback(undefined);
        }}>Use available context</button>}
      </div>}
      {available && <section className="studio-stack" aria-label="Suggested research topics">
        <p><strong>{available.title}</strong></p>
        <h3>Research topics</h3>
        {!suggestions && !topicsError && <p role="status">Finding related studies and preparing research topics…</p>}
        {topicsError && <div className="studio-item"><p role="alert">{topicsError}</p>
          <button className="studio-button secondary" type="button" onClick={() => setTopicRetry(value => value + 1)}>Retry topic search</button></div>}
        {suggestions && <>
          {suggestions.origin === "literature_only" && <p>Topic generation is unavailable. Review the related literature and enter your own idea.</p>}
          {Object.keys(suggestions.provider_errors).length > 0 && <p role="status">Some academic sources are temporarily unavailable.</p>}
          {suggestions.ranking === "embeddings_unavailable" && <p role="status">CiteWise couldn’t check the relevance of candidate papers.</p>}
          {suggestions.origin === "ai" && !suggestions.directions.length && <p>No topics passed the evidence checks.</p>}
          {suggestions.directions.length > 0 && <div className="studio-reference-directions">
            {suggestions.directions.map(item => <article className="studio-item" key={item.id}>
              <strong>{item.topic}</strong>
              <p>{item.relevance}</p>
              <small>{item.paperType}</small>
              <details><summary>View details</summary>
                <p><strong>Approach</strong> {item.approach}</p>
                <p><strong>Possible contribution</strong> {item.contribution}</p>
                <p><strong>Potential gap</strong> {item.gap}</p>
                <p><strong>Evidence limitations</strong> {item.evidence_limitations}</p>
                <ul>{item.evidence.map((row, index) => <li key={index}>
                  <strong>{row.title}</strong> · {row.kind}
                  {row.page && available.paperId && <> · <a href={`${paperFileUrl(available.paperId)}#page=${row.page}`} target="_blank" rel="noreferrer">Page {row.page}</a></>}
                  {row.text && <blockquote>{row.text}</blockquote>}
                </li>)}</ul>
                {item.sources.map(record => <SourceCard key={record.id} source={recommendationSource(record)} />)}
              </details>
              <button type="button" className="studio-button secondary" onClick={() => chooseTopic(item)}>Use This Topic</button>
            </article>)}
          </div>}
          {suggestions.literature.length > 0 ? <details className="studio-item" open={suggestions.origin === "literature_only"}>
            <summary>Related literature ({suggestions.literature.length})</summary>
            {suggestions.literature.map(record => <SourceCard key={record.id} source={recommendationSource(record)}>
              <small>{record.review_basis === "abstract" ? "Relevance screened using title and abstract" : "Relevance screened using title only"}</small>
            </SourceCard>)}
          </details> : suggestions.ranking !== "embeddings_unavailable" && <p>No related literature passed screening.</p>}
        </>}
      </section>}
    </>}
    {(!similar || available) && <form className="studio-stack" onSubmit={event => { event.preventDefault(); void start(); }}>
      {!similar && !!recordingOptions?.topics.length && !project.topic && <div className="studio-actions">
        {recordingOptions.topics.map(topic => <button key={topic} type="button" className="studio-button secondary"
          onClick={() => { pendingPreparedTopic.current = topic; update({ topic }); }}>Prepared topic: {topic}</button>)}
      </div>}
      <label>Research idea<textarea autoComplete="off" maxLength={300} rows={4} value={project.topic} onChange={event => update({ topic: event.target.value })}
        placeholder={similar ? "Use a suggestion or enter your own research idea." : "For example, how do urban trees affect neighborhood temperatures?"} /></label>
      <small>{recordingOptions ? "The demo uses a prepared brief and saved literature for supported topics."
        : "CiteWise identifies the research domain, questions, paper type and search keywords, then searches public academic indexes."}</small>
      {understanding && <p role="status">Understanding your topic…</p>}
      {understandError && <p role="status">{understandError} You can continue and edit the plan yourself.</p>}
      <button type="submit" className={briefShown ? "studio-button secondary" : "studio-button"} disabled={project.topic.trim().length < 2 || understanding}>
        {understanding ? "Analyzing…" : briefShown ? "Analyze again" : "Analyze topic"}</button>
    </form>}
    {briefShown && <ResearchBrief project={project} update={update} busy={understanding} onContinue={() => onResearch({})} />}
  </section>;
}
