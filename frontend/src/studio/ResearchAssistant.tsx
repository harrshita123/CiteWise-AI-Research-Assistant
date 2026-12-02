import { useEffect, useRef, useState } from "react";
import { snapshot, type Claim, type Project } from "./model";
import { orchestraRun, performRunAction, startOrchestra, type OrchestraArtifact, type OrchestraRun } from "./orchestraApi";
import { friendlyReasons } from "./ManuscriptGenerator";
import WorkspaceIcon from "../components/WorkspaceIcon";
import SectionEvidenceSearch from "./SectionEvidenceSearch";

const recording = import.meta.env.MODE === "recording";

type Action = { id: string; icon: React.ComponentProps<typeof WorkspaceIcon>["name"]; label: string; task: "refine" | "assist"; instructions: string; needsSelection?: boolean };
const actions: Action[] = [
  { id: "improve", icon: "edit", label: "Improve writing", task: "refine", instructions: "Improve clarity, flow and academic tone without changing the meaning or adding claims." },
  { id: "expand", icon: "plus", label: "Expand section", task: "refine", instructions: "Expand this section with more detail that the evidence supports." },
  { id: "rewrite", icon: "refresh", label: "Rewrite section", task: "refine", instructions: "Rewrite this section so it is clearer and more concise." },
  { id: "explain", icon: "file", label: "Explain selected text", task: "assist", instructions: "Explain the selected text for the author.", needsSelection: true },
  { id: "compare", icon: "compare", label: "Compare studies", task: "assist", instructions: "Compare how the studies differ in methods, data, populations and findings." },
  { id: "missing", icon: "warning", label: "Identify missing information", task: "assist", instructions: "Identify what evidence or information is still missing from this section." },
];

/** Reveals a prepared answer progressively (recording build only) so it reads like a response being written. */
function ProgressiveAnswer({ text }: { text: string }) {
  const [shown, setShown] = useState(recording ? 0 : text.length);
  useEffect(() => {
    if (!recording) { setShown(text.length); return; }
    setShown(0);
    const step = Math.max(4, Math.ceil(text.length / 60));
    const id = window.setInterval(() => setShown(count => {
      if (count + step >= text.length) { window.clearInterval(id); return text.length; }
      return count + step;
    }), 25);
    return () => window.clearInterval(id);
  }, [text]);
  return <p className="studio-assistant-answer" aria-busy={shown < text.length}>{text.slice(0, shown)}</p>;
}

const questionAction = (instructions: string): Action => ({ id: "question", icon: "search", label: "Source question", task: "assist", instructions });

type Result = { base: string; run: OrchestraRun; artifact: OrchestraArtifact; action: string; sectionId: string };

export default function ResearchAssistant({ project, sectionId, selection, update, accountReady, generating, syncProject, onResearch, onSectionAction, onRestore }: {
  project: Project; sectionId?: string; selection: string; update: (patch: Partial<Project>) => void; accountReady: boolean;
  generating: boolean; syncProject: (project: Project) => Promise<number>; onResearch: () => void;
  onSectionAction: (sectionId: string, action: "expand" | "regenerate" | "review") => void;
  onRestore: (sectionId: string) => void;
}) {
  const [question, setQuestion] = useState("");
  const [starting, setStarting] = useState(false);
  const inFlight = useRef(false);
  const [searchingSection, setSearchingSection] = useState("");
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [running, setRunning] = useState<{ base: string; run: OrchestraRun; action: string; sectionId: string }>();
  const [result, setResult] = useState<Result>();
  const [error, setError] = useState("");
  const latest = useRef(project);
  const resultRef = useRef<HTMLElement>(null);
  useEffect(() => { if (result) resultRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" }); }, [result]);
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
          if (artifact) setResult({ ...running!, run: next, artifact });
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

  useEffect(() => {
    // Suggested prompts load only when the prepared assistant is first opened.
    if (recording) void import("../demo/studioAssistant").then(module => setSuggestions(module.recordingQuestions));
  }, []);

  async function ask(action: Action) {
    if (!section || running || inFlight.current) return;
    inFlight.current = true;
    setStarting(true);
    setError("");
    setResult(undefined);
    try {
      const version = await syncProject(latest.current);
      const excerpt = selection && section.body.includes(selection) ? selection.slice(0, 600) : "";
      const selected = excerpt ? `\nSelected text: "${excerpt}"` : "";
      const run = await startOrchestra(project.id, { version, task: action.task, section_id: section.id,
        instructions: (recording ? action.instructions : action.instructions + selected).slice(0, 900), venue: "article",
        ...(recording && { recording_action: action.id, recording_selection: excerpt }) });
      const details = { base: section.body, run, action: action.label, sectionId: section.id };
      const artifact = run.artifacts?.at(-1);
      if (artifact && ["completed", "awaiting_review"].includes(run.status)) setResult({ ...details, artifact });
      else setRunning(details);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The assistant could not start.");
    } finally {
      inFlight.current = false;
      setStarting(false);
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

  async function decide(accept: boolean, append = false) {
    if (!result || inFlight.current) return;
    if (!accept && !recording) { setResult(undefined); return; }
    inFlight.current = true;
    setStarting(true);
    try {
      const current = latest.current;
      const target = current.sections.find(item => item.id === result.sectionId);
      const text = result.artifact.data.text?.trim();
      const prepared = result.artifact.data.recording_claims;
      if (!target || !text) return;
      const validate = (project: Project) => {
        if (accept && (project.sections.find(row => row.id === target.id)?.body !== result.base ||
          prepared?.some(row => row.sourceId && !project.approved.includes(row.sourceId))))
          throw new Error("The section or its sources changed. Open a new preview before applying changes.");
      };
      validate(current);
      const version = await syncProject(current);
      validate(latest.current);
      await performRunAction(current.id, result.run.id, "review", { version, decision: accept ? "accepted" : "rejected" });
      if (accept) {
        const fresh = latest.current;
        validate(fresh);
        update({
          versions: [snapshot(fresh), ...fresh.versions].slice(0, 30),
          sectionHistory: { ...fresh.sectionHistory, [target.id]: [...(fresh.sectionHistory?.[target.id] ?? []),
            { runId: result.run.id, body: target.body, generated: target.generated, claims: fresh.claims.filter(row => row.sectionId === target.id) }] },
          sections: fresh.sections.map(item => item.id === target.id ? { ...item,
            body: append ? [target.body.trim(), text].filter(Boolean).join("\n\n") : text,
            generated: prepared ? item.generated : { runId: result.run.id, state: "pending_verification" } } : item),
          claims: [...fresh.claims.filter(claim => append || claim.sectionId !== target.id), ...(prepared ?? claimsFor(result.artifact, target.id))],
          ...(!prepared && { verification: fresh.verification && { ...fresh.verification, status: "incomplete" } }),
          ...(!/^(abstract|conclusion|keywords|references)$/i.test(target.title) && { summaryNeedsReview: true }),
        });
      }
      setResult(undefined);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The preview could not be saved.");
    } finally {
      inFlight.current = false;
      setStarting(false);
    }
  }

  const disabled = !section || !accountReady || generating || starting || Boolean(running) || !approved.length;
  const actionRow = (action: Action) => <button key={action.id} type="button" className="studio-assistant-row"
    disabled={disabled || (action.needsSelection && !selection) || (action.task === "refine" &&
      (!section?.body.trim() || ["deterministic", "references"].includes(section.generated?.state ?? "")))}
    onClick={() => void ask(action)}><WorkspaceIcon name={action.icon} size={16} />{action.label}</button>;
  const cited = new Set((result?.artifact.data.claims ?? []).flatMap(claim => claim.passages));
  const sources = (result?.artifact.data.evidence ?? []).filter(row => cited.has(row.alias));

  return <div className="studio-stack studio-assistant">
    <h3>Research assistant</h3>
    <p>{section ? <>Working on <strong>{section.title || "this section"}</strong>{selection ? " · selected text included" : ""}.</> : "Select a section in the manuscript."}</p>
    {!approved.length && <p role="status">Approve sources with full text to use the assistant.</p>}
    {error && <p role="alert">{error}</p>}
    <section aria-label="Writing assistance" className="studio-assistant-group">
      <h4>Writing</h4>{actions.slice(0, 3).map(actionRow)}
      {section && Boolean(project.sectionHistory?.[section.id]?.length) && <button className="studio-assistant-row" type="button" disabled={disabled}
        onClick={() => { setResult(undefined); onRestore(section.id); }}><WorkspaceIcon name="clock" size={16} />Restore previous version</button>}
    </section>
    <section aria-label="Research assistance" className="studio-assistant-group">
      <h4>Research</h4>
      {actions.slice(4).map(actionRow)}
      <button className="studio-assistant-row" type="button" disabled={!section || generating}
        onClick={() => section && setSearchingSection(section.id)}><WorkspaceIcon name="search" size={16} />Find additional research</button>
      {section && !recording && <button className="studio-assistant-row" type="button" disabled={generating}
        onClick={onResearch}>Open Research stage</button>}
      {searchingSection === section?.id && <SectionEvidenceSearch project={project} sectionId={searchingSection} update={update}
        syncProject={syncProject} onClose={() => setSearchingSection("")}
        onUse={action => {
          setSearchingSection("");
          if (recording && action === "expand") void ask(actions[1]);
          else onSectionAction(searchingSection, action);
        }} />}
    </section>
    <section aria-label="Evidence assistance" className="studio-assistant-group">
      <h4>Evidence</h4>{actionRow(actions[3])}
      {section && <button className="studio-assistant-row" type="button" disabled={disabled || !section.body.trim()}
        onClick={() => onSectionAction(section.id, "review")}><WorkspaceIcon name="shield" size={16} />Review statements</button>}
    </section>
    <form className="studio-stack studio-assistant-group" onSubmit={event => {
      event.preventDefault();
      if (!disabled && question.trim()) void ask(questionAction(question.trim()));
    }}>
      <label>Ask about your sources<textarea rows={2} maxLength={700} value={question} onChange={event => setQuestion(event.target.value)}
        placeholder="Ask a question about the evidence" /></label>
      <button type="submit" className="studio-button" disabled={disabled || !question.trim()}>Ask</button>
      {suggestions.length > 0 && <div className="studio-assistant-suggestions" aria-label="Suggested source questions">
        {suggestions.map(prompt => <button type="button" key={prompt} disabled={disabled}
          onClick={() => { setQuestion(prompt); void ask(questionAction(prompt)); }}>{prompt}</button>)}
      </div>}
    </form>
    {(starting || running) && <p role="status" className="studio-assistant-result">Preparing the assistant result…</p>}
    {result && <article ref={resultRef} className="studio-item studio-stack studio-assistant-result" aria-live="polite">
      <strong>{result.action}</strong>
      {result.artifact.data.text ? <ProgressiveAnswer text={result.artifact.data.text} />
        : <p>The available evidence does not answer this request.</p>}
      {result.artifact.data.missing?.length ? <small>Still missing: {result.artifact.data.missing.join("; ")}</small> : null}
      {sources.length > 0 && <details><summary>Supporting sources ({sources.length})</summary>
        <ul className="studio-assistant-citations">{sources.map(row => {
          const source = approved.find(item => item.id === row.source_id);
          return <li key={row.alias}><strong>{row.title}</strong>
            <small>{row.page ? `Page ${row.page}` : row.section}</small><blockquote>{row.text}</blockquote>
            {source?.doi && <a href={`https://doi.org/${source.doi}`} target="_blank" rel="noreferrer">{source.doi}</a>}</li>;
        })}</ul>
      </details>}
      {result.artifact.data.kind === "draft" && result.artifact.data.text && <>
        <small>{recording ? "Prepared preview. The manuscript changes only when you apply it." : "New text is checked against its sources during final review."}</small>
        <div className="studio-actions">
          <button type="button" className="studio-button" disabled={starting || generating} onClick={() => void decide(true)}>Apply changes</button>
          {!recording && <button type="button" className="studio-button secondary" disabled={starting || generating}
            onClick={() => void decide(true, true)}>Add to section</button>}
          <button type="button" className="studio-button secondary" disabled={starting} onClick={() => void decide(false)}>Discard</button>
        </div>
      </>}
      {result.artifact.data.kind === "assist" && <button type="button" className="studio-button secondary" onClick={() => setResult(undefined)}>Close result</button>}
    </article>}
  </div>;
}
