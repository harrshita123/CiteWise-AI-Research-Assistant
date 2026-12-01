import { useCallback, useEffect, useRef, useState } from "react";
import { getLibraryPaper, getPaperStructure, uploadPaper, paperFileUrl, type Paper } from "../services/papersApi";
import { createOutline, fullTextReasons, paperTypes, studioLog, suggestedOutline, traceDescription, type Project } from "./model";
import StudioDiscovery from "./StudioDiscovery";
import ReferencePicker, { type ReferenceChoice } from "./ReferencePicker";
import { referencePlanFor, type ReferenceTopics, type ResearchDirection } from "./referenceDirections";
import LiteratureMatrix from "./LiteratureMatrix";
import { discoveryHandoff, recommendationSource, sameSource, stageReferenceSources } from "./academicDiscovery";
import { loadReferenceTopics, recoverStudioEvidence, understandTopic, type EvidenceRecovery } from "./studioApi";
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


export function StudioPlan({ project, update }: { project: Project; update: Update }) {
  return <details className="studio-item">
    <summary>Review or edit your plan</summary>
    <Planner project={project} update={update} />
    <label>Original contribution<textarea value={project.contribution} onChange={event => update({ contribution: event.target.value })} /></label>
    <label>Paper type<select value={project.paperType} onChange={event => update({ paperType: event.target.value })}>{paperTypes.map(type => <option key={type}>{type}</option>)}</select></label>
  </details>;
}

export function StudioResearch({ project, update, papers, onWrite, accountReady, syncProject }: {
  project: Project; update: Update; papers: Paper[]; onWrite: (patch?: Partial<Project>) => void; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>;
}) {
  const research = useResearchPreparation({ project, update, accountReady, syncProject });
  const [recoveringEvidence, setRecoveringEvidence] = useState(false);
  const pending = project.candidates.filter(source =>
    project.pendingReferenceSources?.includes(source.id) && !project.approved.includes(source.id) &&
    !project.rejectedSources?.includes(source.id));
  const [selection, setSelection] = useState<string[]>([]);
  const approved = project.candidates.filter(source => project.approved.includes(source.id));
  const indexed = approved.filter(source => source.fullTextStatus === "evidence_indexed" ||
    (source.paperId && papers.some(paper => paper.id === source.paperId && paper.status === "ready")));
  const matrixRows = Object.keys(research.preparation?.matrix?.notes ?? project.literatureReview?.notes ?? {}).length;
  const outline = research.preparation?.outline ?? [];
  const steps = [
    { label: "Find research papers", done: approved.length > 0, detail: approved.length ? `${approved.length} sources approved` : "Approve recommended sources below" },
    { label: "Prepare research evidence", done: indexed.length > 0 && !research.acquiring,
      detail: research.acquiring ? "Retrieving open-access full text…" : approved.length ? `${indexed.length} of ${approved.length} with full-text evidence` : "Waiting for sources" },
    { label: "Analyze literature", done: matrixRows > 0, detail: research.preparing ? "Comparing studies and finding gaps…" :
      matrixRows ? `${matrixRows} papers compared · ${research.preparation?.opportunities.length ?? 0} possible gaps` : "Waiting for evidence" },
    { label: "Create plan and outline", done: outline.length > 0, detail: research.preparing ? "Creating your outline…" : outline.length ? `${outline.length} sections planned` : "Waiting for evidence" },
  ];
  const ready = Boolean(research.preparation && !research.stale && (outline.length || research.preparation.plan));
  return <div className="studio-stack">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow"><h2>Research</h2><p>{project.topic}</p></div>
      <button className="studio-button" type="button" disabled={!ready || research.acquiring || recoveringEvidence}
        onClick={() => research.apply(undefined, onWrite)}>Approve direction and open manuscript</button>
    </div>
    <ol className="studio-checklist" aria-label="Research progress">{steps.map(step => <li key={step.label} data-done={step.done || undefined}>
      <strong>{step.label}</strong><small>{step.detail}</small></li>)}</ol>
    {approved.length > 0 && <EvidencePanel project={project} update={update} indexed={indexed.length}
      accountReady={accountReady} syncProject={syncProject} retrieving={research.acquiring}
      onRecovering={setRecoveringEvidence} />}
    {research.processingError && <div role="alert"><p>{research.processingError}</p>
      <button type="button" className="studio-button secondary" onClick={research.retryImport}>Retry full-text retrieval</button></div>}
    {pending.length > 0 && <section className="studio-stack" aria-label="Review suggested references">
      <h3>Suggested from your reference paper</h3>
      <button type="button" className="studio-button secondary" disabled={!pending.some(source => selection.includes(source.id))}
        onClick={() => {
          update({ approved: [...project.approved, ...pending.filter(source => selection.includes(source.id)).map(source => source.id)] });
          setSelection([]);
        }}>Approve selected</button>
      {pending.map(source => <SourceCard key={source.id} source={source}>
        <label className="studio-check"><input type="checkbox" checked={selection.includes(source.id)}
          aria-label={`Select ${source.title}`} onChange={event => setSelection(current => event.target.checked
            ? [...current, source.id] : current.filter(id => id !== source.id))} /> Select</label>
        <button type="button" className="studio-button secondary" onClick={() =>
          update({ rejectedSources: [...(project.rejectedSources ?? []), source.id] })}>Remove</button>
      </SourceCard>)}
    </section>}
    <StudioDiscovery project={project} update={update} papers={papers} />
    <PreparationSummary {...research} onWrite={onWrite} />
    <details className="studio-item"><summary>Edit research plan</summary><StudioPlanFields project={project} update={update} /></details>
    {project.reference && <details className="studio-item"><summary>Reference paper structure</summary><TraceView project={project} update={update} /></details>}
    <details className="studio-item"><summary>Your research notes and gaps</summary><Gaps project={project} update={update} /></details>
    <details className="studio-item"><summary>Edit outline</summary><Outline project={project} update={update} /></details>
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
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<EvidenceRecovery>();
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
      const fresh = response.sources.filter(source => !current.candidates.some(row => sameSource(row, source)));
      if (fresh.length) {
        // Choosing this action approves the relevant, already indexed sources it finds; each can still be removed.
        update({ candidates: [...current.candidates, ...fresh], approved: [...current.approved, ...fresh.map(source => source.id)] });
      }
      setResult(response);
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Evidence search didn’t finish. Try again.");
    } finally {
      inFlight.current = false;
      setRunning(false);
      onRecovering(false);
    }
  }, [onRecovering, syncProject, target, update]);
  const autoAttempted = useRef(false);
  useEffect(() => {
    if (!project.autoRecoverEvidence || !accountReady || approvedPending || retrieving ||
        autoAttempted.current) return;
    const key = `citewise:recovery:${project.id}`;
    try {
      if (sessionStorage.getItem(key)) return;
      sessionStorage.setItem(key, "attempted");
    } catch { /* Use the in-memory guard when browser storage is unavailable. */ }
    autoAttempted.current = true;
    void recover(true);
  }, [accountReady, approvedPending, project.autoRecoverEvidence, project.id, recover, retrieving]);
  const coverage = result?.coverage ?? [];
  return <section className="studio-item studio-stack" aria-label="Evidence">
    <div className="studio-actions"><div className="studio-grow"><h3>Evidence</h3>
      <p>{indexed >= target ? `${indexed} full-text sources indexed (target ${target})` : `${indexed} of ${target} full-text sources indexed`}{indexed >= target ? " — enough to start writing." :
        indexed < 3 ? ". The manuscript would be limited to this evidence." : "."}</p></div>
      {indexed < target && <button type="button" className="studio-button" disabled={running || retrieving || !accountReady}
        onClick={() => void recover()}>
        {running ? "Searching…" : "Find more accessible sources"}</button>}</div>
    <label className="studio-check"><input type="checkbox" checked={Boolean(project.autoRecoverEvidence)}
      onChange={event => update({ autoRecoverEvidence: event.target.checked })} />
      Automatically find and approve relevant open-access sources when coverage is low</label>
    {retrieving && !running && <p role="status">Retrieving full text for approved sources…</p>}
    {running && <p role="status">Searching further results and your research questions, then retrieving relevant open-access
      full text. This can take a few minutes.</p>}
    {error && <p role="alert">{error}</p>}
    {result && <p role="status">{result.sources.length ? `Added ${result.sources.length} indexed ${result.sources.length === 1 ? "source" : "sources"}. ` :
      result.attempts.length ? "No additional accessible sources were found. " : "Evidence check complete. "}
      {result.met_target ? "The indexed source target is met." :
      "The target was not reached within the search budget. You can continue with a limited draft, or add PDFs you can access in Library."}</p>}
    {coverage.length > 0 && <ul className="studio-coverage" aria-label="Evidence coverage by research question">
      {coverage.map(row => <li key={row.question} data-status={row.status}><span>{{ covered: "Covered", limited: "Limited", missing: "Missing" }[row.status]}</span>
        {" "}{row.question} <small>({row.sources.length} {row.sources.length === 1 ? "source" : "sources"})</small></li>)}</ul>}
    {result && result.attempts.length > 0 && <details><summary>Retrieval details ({result.attempts.length} attempts)</summary><ul>
      {result.attempts.map((attempt, index) => <li key={index}>{attempt.title} — {attempt.status === "evidence_indexed" ? "indexed" :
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

export default function StudioWizard({ project, update, papers, libraryState, refresh, pendingReference, onResearch, accountReady, syncProject }: {
  project: Project; update: Update; papers: Paper[]; libraryState: string; refresh: () => void;
  pendingReference: string; onResearch: (patch?: Partial<Project>) => void;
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
    onResearch({ ...understood, ...(available ? {
      ...referencePlanFor(project, available),
      ...stageReferenceSources(project, available, suggestions?.literature ?? []),
    } : {}) });
  }

  function chooseTopic(idea: ResearchDirection) {
    if (!available) return;
    studioLog("REFERENCE TOPIC SELECTED", "complete", project.id, crypto.randomUUID(), { source_count: idea.sources.length });
    const selected = { ...project, topic: idea.topic };
    const patch = referencePlanFor(selected, available, idea);
    onResearch({ ...patch, ...stageReferenceSources(project, available, idea.sources),
      topic: idea.topic, title: !project.title || project.title === project.planningTopic ? idea.topic : project.title });
  }

  return <section className="studio-panel studio-stack studio-understand">
    <h2>{similar ? "Start with a reference" : "What would you like to research?"}</h2>
    {similar && <>
      <ReferencePicker papers={papers} reference={project.reference} pendingId={pendingId} busy={busy}
        libraryState={libraryState} refresh={refresh} onChoose={choice => { void analyze(choice); }} />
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
      <label>Research idea<textarea autoComplete="off" maxLength={300} rows={4} value={project.topic} onChange={event => update({ topic: event.target.value })}
        placeholder={similar ? "Use a suggestion or enter your own research idea." : "For example, how do urban trees affect neighborhood temperatures?"} /></label>
      <small>CiteWise identifies the research domain, questions, paper type and search keywords, then searches public academic indexes.</small>
      {understanding && <p role="status">Understanding your topic…</p>}
      {understandError && <p role="status">{understandError} You can continue and edit the plan yourself.</p>}
      <button type="submit" className="studio-button" disabled={project.topic.trim().length < 2 || understanding}>
        {understanding ? "Analyzing…" : "Analyze topic and find studies"}</button>
    </form>}
    {project.topic.trim() && project.objectives && <StudioPlan project={project} update={update} />}
  </section>;
}
