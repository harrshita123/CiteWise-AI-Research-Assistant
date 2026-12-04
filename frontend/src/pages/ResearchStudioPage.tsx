import { missingManuscriptSources } from "../studio/recordingSources";
import { readinessSummary, sourceReadiness, sourceReadinessText } from "../studio/sourceReadiness";
import { useEffect, useRef, useState } from "react";
import { Link, useOutletContext, useSearchParams } from "react-router-dom";
import type { ConversationState } from "../components/WorkspaceLayout";
import StudioEditor from "../studio/StudioEditor";
import WorkspaceIcon from "../components/WorkspaceIcon";
import StudioWizard, { StudioResearch } from "../studio/StudioWizard";
import StudioProjectList, { projectTitle } from "../studio/StudioProjectList";
import StudioReview from "../studio/StudioReview";
import { getRecordingOptions, type RecordingOptions } from "../studio/studioApi";
import { useProjectSync } from "../studio/useProjectSync";
import { librarySource, useStudioLibrary } from "../studio/StudioSources";
import SavedReferences from "../studio/SavedReferences";
import { sameSource } from "../studio/academicDiscovery";
import { createOutline, createProject, readProjects, stageOf, storageKey, studioLog, studioStages,
  suggestedType, type Mode, type Project, type StudioStage } from "../studio/model";
import "../styles/studio.css";

export default function ResearchStudioPage() {
  const { ownerId, demoMode } = useOutletContext<ConversationState>();
  return demoMode ? <main className="studio"><h1>Research Studio</h1><p>Sign in to the full CiteWise workspace to create a writing project.</p></main> :
    <StudioWorkspace key={ownerId} ownerId={ownerId} />;
}

function StudioWorkspace({ ownerId }: { ownerId: string }) {
  const [query, setQuery] = useSearchParams();
  const [recordingOptions, setRecordingOptions] = useState<RecordingOptions>();
  useEffect(() => {
    if (import.meta.env.MODE !== "recording") return;
    const controller = new AbortController();
    void getRecordingOptions(controller.signal).then(options => {
      if (!controller.signal.aborted) setRecordingOptions(options);
    }).catch(() => { /* The idea and reference fields remain available. */ });
    return () => controller.abort();
  }, []);

  const [operation] = useState(() => crypto.randomUUID());
  const key = storageKey(ownerId);
  const [initial] = useState(() => {
    try { return { projects: readProjects(localStorage.getItem(key)), error: "" }; }
    catch { return { projects: [], error: "Saved projects could not be read. Existing browser data has been left intact." }; }
  });
  const [projects, setProjects] = useState(initial.projects);
  const sync = useProjectSync(ownerId, projects, setProjects);
  const [saveError, setSaveError] = useState("");
  const savedProjects = useRef(initial.projects);
  const [saveAttempt, setSaveAttempt] = useState(0);
  const pendingReference = query.get("reference") ?? "";
  const addPaperId = query.get("add");
  const reviewSourceId = query.get("reviewSource") ?? undefined;
  const [targetId, setTargetId] = useState("");
  const hasReference = useRef("");
  const project = projects.find(item => item.id === query.get("project"));
  const [generatingProject, setGeneratingProject] = useState("");
  const generating = Boolean(project && project.id === generatingProject);
  const library = useStudioLibrary(operation);
  const paperToAdd = addPaperId ? library.papers.find(paper => paper.id === addPaperId && paper.status === "ready") : undefined;
  const stage = project && stageOf(project);
  const topicKey = (topic: string) => topic.normalize("NFKC").trim().replace(/\s+/g, " ").toLowerCase().replace(/[?!.]+$/, "");
  const prepared = project && recordingOptions?.manuscripts.find(row => row.mode === project.mode &&
    topicKey(row.topic) === topicKey(project.topic) && (row.mode !== "similar" || row.referenceId === project.reference?.paperId));
  const missingPrepared = project && prepared ? missingManuscriptSources(prepared.sources, project) : [];

  const sourceProgress = project ? sourceReadinessText(readinessSummary(sourceReadiness(project,
    [...(recordingOptions?.publications ?? []), ...library.papers], import.meta.env.MODE === "recording"), project.candidates.length)) : "";
  const heading = useRef<HTMLHeadingElement>(null);
  const lastStage = useRef<StudioStage>(undefined);
  useEffect(() => {
    if (stage && project?.id) {
      if (stage !== lastStage.current && !(stage === "Research" && reviewSourceId)) heading.current?.focus({ preventScroll: true });
      studioLog("FRONTEND RENDER", stage, project.id, crypto.randomUUID());
    }
    lastStage.current = stage;
  }, [project?.id, reviewSourceId, stage]);

  useEffect(() => {
    studioLog("studio initialization", initial.error ? "context unavailable" : "success", operation, operation, { projects: initial.projects.length });
  }, [initial, operation]);

  useEffect(() => {
    if (initial.error || projects === savedProjects.current) return;
    try {
      localStorage.setItem(key, JSON.stringify(projects));
      savedProjects.current = projects;
      setSaveError("");
      studioLog("draft save", "success", project?.id ?? operation, crypto.randomUUID(), { projects: projects.length });
    } catch {
      studioLog("draft save", "failed", project?.id ?? operation, crypto.randomUUID());
      setSaveError("CiteWise could not save this draft in your browser. Keep this tab open and retry saving.");
    }
  }, [initial.error, key, operation, project?.id, projects, saveAttempt]);

  useEffect(() => {
    if (!pendingReference || query.has("project") || hasReference.current === pendingReference || initial.error) {
      if (!pendingReference) hasReference.current = "";
      return;
    }
    hasReference.current = pendingReference;
    const created = createProject("similar");
    setProjects(previous => [created, ...previous]);
    studioLog("project creation", "success", created.id, crypto.randomUUID());
    setQuery({ project: created.id, reference: pendingReference }, { replace: true });
  }, [pendingReference, query, setQuery, initial.error]);

  function newProject(mode: Mode) {
    const created = createProject(mode);
    setProjects(previous => [created, ...previous]);
    studioLog("project creation", "success", created.id, crypto.randomUUID());
    setQuery({ project: created.id });
  }

  function updateProject(id: string, patch: Partial<Project>) {
    setProjects(previous => previous.map(item => item.id === id ? { ...item, ...patch, updated: new Date(Math.max(Date.now(), (Date.parse(item.updated) || 0) + 1)).toISOString() } : item));
  }

  function update(patch: Partial<Project>) {
    if (project) updateProject(project.id, patch);
  }

  function startResearch(patch: Partial<Project> = {}) {
    if (!project) return;
    const next = { ...project, ...patch };
    studioLog("TOPIC ANALYSIS", "requirements ready", project.id, crypto.randomUUID());
    update({ ...patch, planningTopic: next.topic, paperType: patch.paperType ?? (project.sections.length || (project.planningTopic && project.paperType !== suggestedType(project.planningTopic))
      || (!project.planningTopic && project.objectives) ? project.paperType : suggestedType(next.topic)),
      stage: "Research", step: project.mode === "new" ? 2 : 4, editor: false });
  }

  function openWriting(patch: Partial<Project> = {}) {
    if (!project?.topic.trim()) return;
    const sections = project.sections.length ? project.sections : createOutline({ ...project, ...patch });
    if (!project.sections.length) studioLog("OUTLINE GENERATION", "completed", project.id, crypto.randomUUID(), { sections: sections.length });
    update({ ...patch, stage: "Write", editor: true, sections, title: project.title || project.topic, current: patch.current || project.current || sections[0]?.id || "" });
  }

  function changeStage(next: StudioStage) {
    if (generating || next === stage) return;
    if (next === "Write") openWriting();
    else update({ stage: next, editor: false });
  }

  const ordered = [...projects].sort((first, second) => second.updated.localeCompare(first.updated));

  return <main className={`studio ${stage === "Write" ? "studio-wide" : ""}`}>
    <header className="studio-header">
      {project && <Link to="/studio">← Research Studio</Link>}
      <h1 ref={heading} tabIndex={-1}>{project ? project.title || (stage !== "Understand" ? projectTitle(project) : project.mode === "new" ? "Start New Research" : "Build on Existing Research") : "Research Studio"}</h1>
      {!project && <p>Bring an idea or a reference paper. Find sources and build your manuscript in one place.</p>}
    </header>
    {initial.error && <p role="alert" className="studio-note">{initial.error}</p>}
    {saveError && <div role="alert" className="studio-note">{saveError} <button className="studio-button secondary" type="button" onClick={() => setSaveAttempt(value => value + 1)}>Retry save</button></div>}
    {(sync.status === "offline" || sync.error) && <div className="studio-note" role="status">
      {sync.error || "Account sync is unavailable. You can still work on the browser copy."}{" "}
      <button className="studio-button secondary" disabled={!!sync.pending} type="button" onClick={sync.retrySync}>Reconnect</button>
      {project && sync.isConflict(project.id) && <button className="studio-button secondary" type="button" onClick={() => {
        const copy = { ...project, id: crypto.randomUUID(), title: (project.title || project.topic) + " (browser copy)", updated: new Date().toISOString() };
        setProjects(previous => [copy, ...previous.filter(item => item.id !== project.id)]);
        setQuery({ project: copy.id });
        sync.retrySync();
      }}>Save browser copy as a separate project</button>}
    </div>}
    {project ? <>
      <nav aria-label="Research workflow"><ol className="studio-stage-nav">
        {studioStages.map(item => <li key={item}><button className="studio-step" type="button" aria-current={stage === item ? "step" : undefined}
          disabled={item !== stage && (generating || (item !== "Understand" && (!project.topic.trim() || (item === "Research"
            ? stage === "Understand" && !project.objectives && project.step === 0
            : !project.sections.length))))}
          onClick={() => changeStage(item)}>{item}</button></li>)}
      </ol></nav>
      {stage === "Understand" && <StudioWizard key={project.id} project={project} update={update} papers={library.papers} libraryState={library.state} refresh={library.refresh}
        pendingReference={pendingReference} recordingOptions={recordingOptions} onResearch={startResearch} accountReady={sync.status === "ready"} syncProject={sync.syncProject} />}
      {stage === "Research" && <StudioResearch key={project.id} project={project} update={update} papers={library.papers} libraryState={library.state} onWrite={openWriting} refreshLibrary={library.refresh}
        preparedPublications={recordingOptions?.publications} missingPrepared={missingPrepared}
        reviewSourceId={reviewSourceId} accountReady={sync.status === "ready"} syncProject={sync.syncProject} />}
      {(stage === "Write" || stage === "Review & Export") && <p className="studio-note" aria-label="Source readiness">{sourceProgress}</p>}
      {stage === "Write" && <StudioEditor key={project.id} project={project} missingPrepared={missingPrepared.length > 0} update={update} papers={library.papers} libraryState={library.state} refresh={library.refresh}
        saved={!saveError && !sync.pending} accountReady={sync.status === "ready"} syncProject={sync.syncProject} adoptServerCopy={sync.adoptServerCopy}
        onGenerationChange={setGeneratingProject}
        onResearch={() => changeStage("Research")} onReview={() => changeStage("Review & Export")} />}
      {stage === "Review & Export" && <StudioReview project={project} update={update} onWrite={sectionId => openWriting(sectionId ? { current: sectionId } : {})} accountReady={sync.status === "ready"}
        syncProject={sync.syncProject} adoptServerCopy={sync.adoptServerCopy} />}
    </> :
      <>
        {query.has("project") && <p role="status">{sync.status === "loading" ? "Opening your project…" : "This project is unavailable for your account."}</p>}
        {addPaperId && <section className="studio-panel studio-stack">
          <h2>Add a paper to a project</h2>
          {paperToAdd ? <form className="studio-stack" onSubmit={event => {
            event.preventDefault();
            const target = projects.find(item => item.id === targetId);
            if (!target) return;
            const source = librarySource(paperToAdd);
            const existing = target.candidates.find(item => sameSource(item, source));
            const referenceId = existing?.id ?? source.id;
            updateProject(target.id, {
              stage: "Research", editor: false,
              ...(existing ? {} : { candidates: [...target.candidates, source] }),
              ...(!target.approved.includes(referenceId) && {
                pendingReferenceSources: [...new Set([...(target.pendingReferenceSources ?? []), referenceId])],
                rejectedSources: target.rejectedSources?.filter(id => id !== referenceId),
              }),
            });
            setQuery({ project: target.id, reviewSource: referenceId }, { replace: true });
          }}>
            <p>{paperToAdd.publication_identity?.title || paperToAdd.filename}</p>
            {ordered.length ? <><label>Project<select required value={targetId} onChange={event => setTargetId(event.target.value)}>
              <option value="">Choose a project</option>
              {ordered.map(item => <option key={item.id} value={item.id}>{projectTitle(item)}</option>)}
            </select></label><button className="studio-button" disabled={!targetId || Boolean(initial.error)}>Add for source review</button></>
              : <p>Create a research project to add this paper.</p>}
          </form> : <p role="status">{library.state === "loading" ? "Checking your Library…" : "This paper is unavailable for source review."}</p>}
        </section>}
        <div className="studio-pair studio-entry">
          <section className="studio-panel studio-stack">
            <span className="studio-entry-icon" aria-hidden="true"><WorkspaceIcon name="edit" size={30} /></span>
            <h2>Start New Research</h2>
            <p>Turn your research idea into a structured, evidence-backed paper.</p>
            <button className="studio-button" type="button" disabled={!!initial.error} onClick={() => newProject("new")}>Start New Research</button>
          </section>
          <section className="studio-panel studio-stack">
            <span className="studio-entry-icon" aria-hidden="true"><WorkspaceIcon name="library" size={30} /></span>
            <h2>Build on Existing Research</h2>
            <p>Use an existing research paper as a structural guide for a new, original paper.</p>
            <button className="studio-button secondary" type="button" disabled={!!initial.error} onClick={() => newProject("similar")}>Build on Existing Research</button>
          </section>
        </div>
        <div className="studio-home-lists">
          <StudioProjectList projects={ordered} onRename={(id, title) => updateProject(id, { title })}
            onContinue={id => updateProject(id, { editor: true, stage: "Write" })} onDelete={sync.deleteProject} />
          <SavedReferences ownerId={ownerId} projects={ordered} papers={library.papers} onReuse={(id, source) => {
            setProjects(previous => previous.map(project => project.id !== id ||
              project.candidates.some(candidate => sameSource(candidate, source)) ? project : {
                ...project, updated: new Date(Math.max(Date.now(), (Date.parse(project.updated) || 0) + 1)).toISOString(),
                ...(project.topic.trim() && project.objectives && { stage: "Research" as const }),
                candidates: [...project.candidates, source],
                pendingReferenceSources: [...(project.pendingReferenceSources ?? []), source.id],
                rejectedSources: project.rejectedSources?.filter(rejected => rejected !== source.id),
              }));
            setQuery({ project: id });
          }} />
        </div>
      </>}
  </main>;
}
