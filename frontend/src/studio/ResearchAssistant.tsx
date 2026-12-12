import { useEffect, useRef, useState } from "react";
import { snapshot, type Claim, type Project } from "./model";
import { orchestraRun, performRunAction, startOrchestra, type OrchestraArtifact, type OrchestraRun } from "./orchestraApi";
import { friendlyReasons } from "./ManuscriptGenerator";

type Action = { label: string; task: "refine" | "assist"; instructions: string; needsSelection?: boolean };
const actions: Action[] = [
  { label: "Improve writing", task: "refine", instructions: "Improve clarity, flow and academic tone without changing the meaning or adding claims." },
  { label: "Expand section", task: "refine", instructions: "Expand this section with more detail that the evidence supports." },
  { label: "Rewrite section", task: "refine", instructions: "Rewrite this section so it is clearer and more concise." },
  { label: "Explain selected text", task: "assist", instructions: "Explain the selected text for the author.", needsSelection: true },
  { label: "Compare studies", task: "assist", instructions: "Compare how the studies differ in methods, data, populations and findings." },
  { label: "Identify missing information", task: "assist", instructions: "Identify what evidence or information is still missing from this section." },
];

type Result = { run: OrchestraRun; artifact: OrchestraArtifact; action: string; sectionId: string };

export default function ResearchAssistant({ project, sectionId, selection, update, accountReady, generating, syncProject, onResearch }: {
  project: Project; sectionId?: string; selection: string; update: (patch: Partial<Project>) => void; accountReady: boolean;
  generating: boolean; syncProject: (project: Project) => Promise<number>; onResearch: () => void;
}) {
  const [question, setQuestion] = useState("");
  const [running, setRunning] = useState<{ run: OrchestraRun; action: string; sectionId: string }>();
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState("");
  const latest = useRef(project);
  latest.current = project;
  const section = project.sections.find(item => item.id === sectionId);
  const approved = project.candidates.filter(source => project.approved.includes(source.id));

  useEffect(() => {
    if (!running) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      try {
        const next = await orchestraRun(project.id, running!.run.id);
        if (stopped) return;
        if (["awaiting_review", "completed"].includes(next.status)) {
          const artifact = next.artifacts?.at(-1);
          if (artifact) setResult({ run: next, artifact, action: running!.action, sectionId: running!.sectionId });
          setRunning(undefined);
          return;
        }
        if (["failed", "cancelled"].includes(next.status)) {
          setError(friendlyReasons[next.reason ?? ""] ?? "The assistant could not answer with the available evidence.");
          setRunning(undefined);
          return;
        }
      } catch (failure) {
        if (!stopped) setError(failure instanceof Error ? failure.message : "The assistant is unavailable.");
      }
      if (!stopped) timer = window.setTimeout(poll, 1500);
    }
    timer = window.setTimeout(poll, 800);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [project.id, running]);

  async function ask(action: Action | { label: string; task: "assist"; instructions: string }) {
    if (!section || running) return;
    setError("");
    setResult(undefined);
    try {
      const version = await syncProject(latest.current);
      const selected = selection && section.body.includes(selection) ? `\nSelected text: "${selection.slice(0, 600)}"` : "";
      const run = await startOrchestra(project.id, { version, task: action.task, section_id: section.id,
        instructions: (action.instructions + selected).slice(0, 900), venue: "article" });
      const saved = ["awaiting_review", "completed"].includes(run.status) ? run.artifacts?.at(-1) : undefined;
      // The same request on unchanged text returns its saved result: show it at once, with no model call.
      if (saved) setResult({ run, artifact: saved, action: action.label, sectionId: section.id });
      else setRunning({ run, action: action.label, sectionId: section.id });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The assistant could not start.");
    }
  }

  function claimsFor(artifact: OrchestraArtifact, target: string): Claim[] {
    const evidence = new Map((artifact.data.evidence ?? []).map(row => [row.alias, row]));
    return (artifact.data.claims ?? []).flatMap(claim => {
      const source = claim.passages.map(alias => evidence.get(alias)).find(Boolean);
      if (!source || !project.approved.includes(source.source_id)) return [];
      return [{ id: crypto.randomUUID(), text: claim.text, sectionId: target, sourceId: source.source_id, passageId: source.id,
        locator: String(source.page ?? source.section ?? ""), passage: source.text.slice(0, 1200), status: "Not checked" as const,
        identity: source.identity, sourceFormat: source.source_format, evidenceVersion: source.version, origin: "generated" as const }];
    });
  }

  async function insert(replace: boolean) {
    if (!result) return;
    const current = latest.current;
    const target = current.sections.find(item => item.id === result.sectionId);
    const text = result.artifact.data.text?.trim();
    if (!target || !text) return;
    try {
      await performRunAction(current.id, result.run.id, "review", { version: await syncProject(current), decision: "accepted" });
    } catch { /* The draft can still be inserted; the run record is only an audit trail. */ }
    const fresh = latest.current;
    const body = replace ? text : [target.body.trim(), text].filter(Boolean).join("\n\n");
    update({
      versions: [snapshot(fresh), ...fresh.versions].slice(0, 30),
      sections: fresh.sections.map(item => item.id === target.id ? { ...item, body,
        generated: { runId: result.run.id, state: "pending_verification" } } : item),
      claims: [...fresh.claims.filter(claim => !replace || claim.sectionId !== target.id), ...claimsFor(result.artifact, target.id)],
      verification: fresh.verification && { ...fresh.verification, status: "incomplete" },
    });
    setResult(undefined);
  }

  const sources = (artifact: OrchestraArtifact) => {
    const cited = new Set((artifact.data.claims ?? []).flatMap(claim => claim.passages));
    return [...new Map((artifact.data.evidence ?? []).filter(row => cited.has(row.alias))
      .map(row => [row.source_id, `${row.title}${row.page ? `, p. ${row.page}` : row.section ? `, ${row.section}` : ""}`])).values()];
  };

  return <div className="studio-stack studio-assistant">
    <h3>Research assistant</h3>
    <p>{section ? <>Working on <strong>{section.title || "this section"}</strong>{selection ? " · selected text included" : ""}.</> : "Select a section in the manuscript."}</p>
    <div className="studio-assistant-actions">
      {actions.map(action => <button key={action.label} type="button" className="studio-button secondary"
        disabled={!section || !accountReady || generating || Boolean(running) || !approved.length || (action.needsSelection && !selection)}
        onClick={() => void ask(action)}>{action.label}</button>)}
      <button type="button" className="studio-button secondary" onClick={onResearch}>Find additional research</button>
    </div>
    <form className="studio-stack" onSubmit={event => {
      event.preventDefault();
      if (question.trim()) void ask({ label: "Question", task: "assist", instructions: question.trim() });
    }}>
      <label>Ask about your sources<textarea rows={3} maxLength={700} value={question} onChange={event => setQuestion(event.target.value)}
        placeholder="For example, which studies report limitations of their datasets?" /></label>
      <button type="submit" className="studio-button" disabled={!section || !question.trim() || !accountReady || generating || Boolean(running)}>Ask</button>
    </form>
    {!approved.length && <p role="status">Approve sources with full text to use the assistant.</p>}
    {running && <p role="status">{running.action}: reading your sources…</p>}
    {error && <p role="alert">{error}</p>}
    {result && <article className="studio-item studio-stack">
      <strong>{result.action}</strong>
      {result.artifact.data.text ? <p className="studio-assistant-answer">{result.artifact.data.text}</p>
        : <p>The available evidence does not answer this request.</p>}
      {result.artifact.data.missing?.length ? <small>Still missing: {result.artifact.data.missing.join("; ")}</small> : null}
      {sources(result.artifact).length > 0 && <details><summary>Based on {sources(result.artifact).length} source{sources(result.artifact).length > 1 ? "s" : ""}</summary>
        <ul>{sources(result.artifact).map(item => <li key={item}>{item}</li>)}</ul></details>}
      {result.artifact.data.kind === "draft" && result.artifact.data.text && <>
        <small>New text is checked against its sources during final review.</small>
        <div className="studio-actions">
          <button type="button" className="studio-button" onClick={() => void insert(true)}>Replace section</button>
          <button type="button" className="studio-button secondary" onClick={() => void insert(false)}>Add to section</button>
          <button type="button" className="studio-button secondary" onClick={() => setResult(undefined)}>Dismiss</button>
        </div>
      </>}
      {result.artifact.data.kind === "assist" && <button type="button" className="studio-button secondary" onClick={() => setResult(undefined)}>Close</button>}
    </article>}
  </div>;
}
