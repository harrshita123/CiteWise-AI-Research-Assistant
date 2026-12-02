import { useEffect, useRef, useState } from "react";
import { paperFileUrl, type Paper } from "../services/papersApi";
import { paperTypes, studioLog, recordingPreparationKey, type Project } from "./model";
import { acquireStudioReferences, prepareStudioResearch, type ResearchPreparation } from "./studioApi";
import { sameSource } from "./academicDiscovery";
import { librarySource } from "./StudioSources";
import { mergeExtractedMatrix } from "./reviewMatrix";

type Props = {
  project: Project;
  papers: Paper[];
  libraryState: string;
  accountReady: boolean;
  syncProject: (project: Project) => Promise<number>;
  update: (patch: Partial<Project>) => void;
};

const planLabels = {
  domain: "Domain", problem: "Research problem", objectives: "Objectives", researchQuestions: "Research questions",
  direction: "Direction", assumptions: "Assumptions", unknowns: "Unknowns", contribution: "Possible contribution", paperType: "Paper type",
} as const;

export function useResearchPreparation({ project, papers, libraryState, accountReady, syncProject, update }: Props) {
  const latest = useRef({ project, update });
  latest.current = { project, update };
  const mounted = useRef(false);
  const inProgress = useRef(false);
  const [acquiring, setAcquiring] = useState(false);
  const [processingError, setProcessingError] = useState("");
  const [acquisitionRetry, setAcquisitionRetry] = useState(0);
  const [preparing, setPreparing] = useState(false);
  const [preparationError, setPreparationError] = useState("");
  const [preparationRetry, setPreparationRetry] = useState(0);
  const [result, setResult] = useState<{ key: string; data: ResearchPreparation; updated: string }>();
  const indexed = papers.filter(paper => paper.status === "ready").map(librarySource);
  const reusable = project.candidates.flatMap(source => {
    if (!project.approved.includes(source.id) || source.paperId) return [];
    const match = indexed.find(paper => sameSource(source, paper));
    return match ? [{ ...source, paperId: match.paperId, fullTextStatus: match.fullTextStatus,
      fullTextReason: null, identity: match.identity, access: match.access }] : [];
  });
  const reusableKey = JSON.stringify(reusable);
  useEffect(() => {
    if (reusableKey === "[]") return;
    const replacements = new Map((JSON.parse(reusableKey) as Project["candidates"]).map(source => [source.id, source]));
    const current = latest.current.project;
    latest.current.update({ candidates: current.candidates.map(source => source.paperId ? source : replacements.get(source.id) ?? source) });
  }, [reusableKey]);

  const pendingIds = JSON.stringify(project.candidates.filter(source => project.approved.includes(source.id) &&
    source.fullTextGrant && !source.paperId && !source.fullTextStatus).map(source => source.id).slice(0, 8));
  const approvedEvidence = project.candidates
    .filter(source => project.approved.includes(source.id) && source.paperId)
    .map(source => [source.id, source.paperId]);
  const recording = import.meta.env.MODE === "recording";
  const evidenceKey = recording ? recordingPreparationKey(project) : JSON.stringify([project.topic, approvedEvidence]);
  const cached = recording && project.recordingPreparation?.key === evidenceKey ? project.recordingPreparation : undefined;
  const hasAttachedPapers = approvedEvidence.length > 0;

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!accountReady || libraryState === "loading" || reusableKey !== "[]" || pendingIds === "[]" || processingError || inProgress.current) return;
    const timer = window.setTimeout(() => {
      const snapshot = latest.current.project;
      const sourceIds = JSON.parse(pendingIds) as string[];
      inProgress.current = true;
      setAcquiring(true);
      void syncProject(snapshot).then(version => {
        if (!mounted.current) return;
        return acquireStudioReferences(snapshot.id, version, sourceIds);
      }).then(response => {
        if (!mounted.current || !response) return;
        const current = latest.current.project;
        const imported = new Map(response.sources.map(source => [source.source_id, source]));
        if (!sourceIds.every(id => imported.has(id))) throw new Error("Incomplete import response.");
        latest.current.update({ candidates: current.candidates.map(source => {
          const next = imported.get(source.id);
          return next && current.approved.includes(source.id)
            ? { ...source, fullTextStatus: next.status, paperId: next.paper_id, fullTextReason: next.reason ?? null }
            : source;
        }) });
      }).catch(() => {
        if (mounted.current) setProcessingError("Full-text retrieval didn’t finish. Retry when account storage is available.");
      }).finally(() => {
        inProgress.current = false;
        if (mounted.current) setAcquiring(false);
      });
    }, 120);
    return () => window.clearTimeout(timer);
  }, [accountReady, acquiring, acquisitionRetry, libraryState, pendingIds, processingError, reusableKey, syncProject]);

  useEffect(() => {
    if (!accountReady || cached || !hasAttachedPapers || acquiring || (pendingIds !== "[]" && !processingError) ||
        !latest.current.project.topic.trim()) return;
    let active = true;
    const timer = window.setTimeout(() => {
      const snapshot = latest.current.project;
      setPreparing(true);
      setPreparationError("");
      void syncProject(snapshot).then(version => {
        if (!active) return;
        return prepareStudioResearch(snapshot.id, version);
      }).then(data => {
        if (!active || !data) return;
        setResult({ key: evidenceKey, data, updated: snapshot.updated });
        if (recording) latest.current.update({ recordingPreparation: { key: evidenceKey, data } });
      }).catch(() => {
        if (active) setPreparationError("Research preparation didn’t finish. Try again.");
      }).finally(() => { if (active) setPreparing(false); });
    }, recording ? 0 : 350);
    return () => { active = false; window.clearTimeout(timer); setPreparing(false); };
  }, [accountReady, acquiring, cached, evidenceKey, hasAttachedPapers, pendingIds, preparationRetry, processingError, recording, syncProject]);

  const current = cached ? { ...cached, updated: project.updated } : result?.key === evidenceKey ? result : undefined;
  function refresh() {
    if (recording) latest.current.update({ recordingPreparation: undefined });
    setPreparationRetry(value => value + 1);
  }
  function apply(editedPlan?: ResearchPreparation["plan"], next?: (patch: Partial<Project>) => void) {
    if (!current || latest.current.project.updated !== current.updated) {
      refresh();
      return;
    }
    const { data } = current;
    const currentProject = latest.current.project;
    const gaps = [...currentProject.gaps];
    for (const item of data.opportunities) {
      if (!gaps.some(gap => gap.sourceId === item.sourceId && gap.description === item.description)) {
        gaps.push({ id: crypto.randomUUID(), ...item });
      }
    }
    (next ?? latest.current.update)({ ...(editedPlan ?? data.plan), gaps,
      ...(data.matrix && { literatureReview: mergeExtractedMatrix(currentProject.literatureReview, data.matrix) }),
      ...(data.outline.length && { preparedOutline: data.outline }) });
    studioLog("RESEARCH CONTEXT APPROVAL", "complete", currentProject.id, crypto.randomUUID(), {
      gaps: data.opportunities.length, headings: data.outline.length,
    });
  }

  return {
    acquiring, processingError, preparing, preparationError, refresh, apply,
    preparation: current?.data,
    stale: current && current.updated !== project.updated,
    retryImport: () => { setProcessingError(""); setAcquisitionRetry(value => value + 1); },
  };
}

export function PreparationSummary({ preparation, preparing, preparationError, refresh, apply, stale }:
  Pick<ReturnType<typeof useResearchPreparation>, "preparation" | "preparing" | "preparationError" | "refresh" | "apply" | "stale">
  & { onWrite?: (patch: Partial<Project>) => void }) {
  const [draft, setDraft] = useState<{ base: ResearchPreparation; edits: NonNullable<ResearchPreparation["plan"]> }>();
  const plan = draft?.base === preparation ? draft?.edits : preparation?.plan;
  return <section className="studio-item studio-stack" aria-label="Research preparation">
    <h3>Research direction</h3>
    {preparing && <p role="status">Preparing context from approved sources…</p>}
    {preparationError && <p role="alert">{preparationError}</p>}
    {preparation?.plan ? <p>{preparation.plan.objectives || preparation.plan.direction || preparation.plan.problem}</p>
      : <p>{preparation?.origin === "indexed_evidence_only" ? "Evidence is ready to review. Automated planning is unavailable."
        : "Approve and index source PDFs to prepare an evidence-based plan."}</p>}
    {preparation && <small>{preparation.evidence.length} indexed passages available for preparation</small>}
    {preparation?.plan?.domain && <p><small>Domain · {preparation.plan.domain}{preparation.plan.paperType ? ` · ${preparation.plan.paperType}` : ""}</small></p>}
    {preparation && preparation.evidence.length > 0 && <details><summary>Review source passages</summary>
      <ul>{preparation.evidence.map(row => {
        const url = paperFileUrl(row.paperId);
        const hasPreview = !url.endsWith("/source-preview-unavailable.html");
        return <li key={row.id}>
          {row.page && (hasPreview
            ? <a href={`${url}#page=${row.page}`} target="_blank" rel="noreferrer">PDF page {row.page}</a>
            : <span>PDF page {row.page}</span>)}
          {row.section && <>{row.page ? " · " : ""}{row.section}</>}
          <blockquote>{row.text}</blockquote>
        </li>;
      })}</ul>
    </details>}
    {preparation && plan && <details><summary>View or edit proposed plan</summary>
      <div className="studio-stack">{Object.entries(planLabels).map(([field, label]) => {
        const key = field as keyof typeof planLabels;
        const change = (value: string) => setDraft({ base: preparation, edits: { ...plan, [key]: value } });
        return <label key={key}>{label}{key === "paperType"
          ? <select value={plan.paperType} onChange={event => change(event.target.value)}>
            {paperTypes.map(type => <option key={type}>{type}</option>)}
          </select>
          : <textarea value={plan[key] ?? ""} rows={2} maxLength={key === "domain" ? 150 : 600}
            onChange={event => change(event.target.value)} />}</label>;
      })}</div>
    </details>}
    {preparation && preparation.opportunities.length > 0 && <details>
      <summary>Research gap suggestions ({preparation.opportunities.length})</summary>
      <ul>{preparation.opportunities.map(item => {
        const source = preparation.evidence.find(row => item.evidenceIds?.includes(row.id)) ??
          preparation.evidence.find(row => row.sourceId === item.sourceId && row.page === item.page);
        return <li key={`${item.sourceId}:${item.description}`}>
          <strong>{item.kind}</strong> · {item.description}
          {source?.page ? <> · <a href={`${paperFileUrl(source.paperId)}#page=${source.page}`} target="_blank" rel="noreferrer">Page {source.page}</a></> :
            source?.section && <> · {source.section}</>}
        </li>;
      })}</ul>
    </details>}
    {preparation && preparation.outline.length > 0 && <details>
      <summary>Suggested outline</summary><ol>{preparation.outline.map(heading => <li key={heading}>{heading}</li>)}</ol>
    </details>}
    <div className="studio-actions">
      {preparation && !stale && (preparation.outline.length > 0 || Boolean(preparation.plan)) &&
        <button type="button" className="studio-button secondary" onClick={() => apply(plan)}>Save this plan</button>}
      {(stale || preparationError) && <button type="button" className="studio-button secondary" disabled={preparing} onClick={refresh}>Refresh preparation</button>}
    </div>
  </section>;
}
