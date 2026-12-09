import { useCallback, useEffect, useRef, useState } from "react";
import type { Project } from "./model";
import { orchestraCapabilities, orchestraRun, orchestraRuns, performRunAction, startOrchestra,
  type OrchestraCapabilities, type OrchestraRun, type SectionAction } from "./orchestraApi";

/** A request from a section's action menu; nonce makes repeated requests for the same action distinct. */
export type SectionRequest = { sectionId: string; action: SectionAction; replace: boolean; nonce: number; excerpt?: string };
const ACTION_LABELS: Record<SectionAction, string> = { regenerate: "Rewriting section", expand: "Adding evidence to section",
  improve: "Improving section", review: "Reviewing statements", correct: "Correcting from evidence" };
import { getStudioProject } from "./studioApi";
import { originalityStageLabel } from "./originality";
import { isActive, latestWritingRun, mergeRun, shouldAdopt, TERMINAL } from "./runSync";

const DRAFTING = new Set(["section", "literature", "keywords", "search_methods", "results", "author_methods"]);
const RETRYABLE_STOP = new Set(["budget_exhausted", "provider_request_exceeds_budget", "provider_accounting_unavailable", "research_context_changed"]);

export const friendlyReasons: Record<string, string> = {
  ollama_capacity: "Waiting for the shared AI device or your account's request limit. Your completed work is saved.",
  ollama_unreachable: "The private AI device is temporarily disconnected. Your completed work is saved.",
  ollama_timeout: "The local AI model took too long on one section. Resume to continue from that section.",
  ollama_queue_timeout: "The local AI model was busy. Resume to continue.",
  ollama_model_not_installed: "The local AI model is not installed.",
  ollama_empty_output: "The local AI model returned no text for one section. Resume to try that section again.",
  model_context_too_large: "One section needed more evidence than the model can read at once. Resume to try with less context.",
  indexed_evidence_required: "No indexed full-text evidence is available yet. Add sources with accessible full text.",
  research_context_changed: "The manuscript or its source evidence changed during generation. Your completed sections are saved.",
  unknown_citation: "The model cited evidence that was not provided, so that section was not saved. Resume to retry it.",
  invalid_agent_output: "The model returned text CiteWise could not use for one section. Resume to retry it.",
  truncated: "The model stopped early on one section. Resume to retry it.",
  worker_interrupted: "Generation was interrupted. Resume to continue from where it stopped.",
  stage_unavailable: "A step could not finish. Resume to continue.",
  budget_exhausted: "This run reached its request limit. Completed sections are saved. Continue to write the rest.",
  transport_disabled: "AI writing is not enabled in this workspace.",
  author_content_present: "This section contains text you wrote. Confirm replacing it to regenerate the section.",
  section_text_required: "Write or generate this section first.",
  section_not_generated: "This section is built from your project records and is not written by the AI.",
};

const ORIGINALITY_STATUS: Record<string, string> = {
  no_unresolved_issues: "no unresolved issues detected under the selected policy", revision_required: "revision required",
  human_review_required: "human review required", insufficient_source_coverage: "insufficient source coverage",
  regenerating: "revising affected sections", failed: "check unavailable",
};

export function progressLabel(run: OrchestraRun | undefined, project: Project) {
  if (!run) return "";
  if (run.status === "completed") return "Ready for review";
  if (run.status === "failed") return "Generation paused";
  if (run.status === "cancelled") return "Generation cancelled";
  if (run.status === "pending" && run.reason === "ollama_capacity") return "Waiting for the AI device";
  const role = run.stages[run.cursor];
  if (run.task === "section_action") {
    const section = project.sections.find(item => item.id === run.section_id);
    const label = role === "final_verify" ? "Reviewing research accuracy" : role === "references" ? "Preparing references"
      : ACTION_LABELS[(run.action ?? "regenerate") as SectionAction];
    return `${label}${section ? ` · ${section.title}` : ""}`;
  }
  const section = project.sections.find(item => item.id === run.stage_sections?.[run.cursor]);
  const originality = originalityStageLabel(role, run.stage_attempts?.[run.cursor], run.stage_actions?.[run.cursor]);
  if (originality) return `${originality}${section ? ` · ${section.title}` : ""}`;
  if (role === "final_verify" && run.stage_attempts?.[run.cursor]) return "Verifying supporting evidence again";
  if (role === "matrix") return "Analyzing literature";
  if (role && DRAFTING.has(role) && run.stage_retries?.[run.cursor]) return `Finding more evidence${section ? ` · ${section.title}` : ""}`;
  if (role && DRAFTING.has(role)) return `Writing manuscript${section ? ` · ${section.title}` : ""}`;
  if (role === "final_verify") return "Reviewing research accuracy";
  if (role === "references") return "Preparing references";
  return "Preparing research evidence";
}

export function sectionProgress(run: OrchestraRun) {
  // A retry redrafts a section verification emptied; it is not an additional section.
  const drafting = run.stages.map((role, index) => ({ role, index }))
    .filter(item => DRAFTING.has(item.role) && !run.stage_retries?.[item.index] && run.stage_actions?.[item.index] !== "originality");
  return { done: drafting.filter(item => item.index < run.cursor).length, total: drafting.length };
}

type Props = {
  project: Project; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onRunChange: (run: OrchestraRun | undefined) => void;
  onResearch: () => void; onReview: () => void; onOriginality?: () => void; onRefine?: () => void; request?: SectionRequest;
  /** Called once a section request is accepted, so the caller clears it and a re-mount cannot submit it again. */
  onRequestTaken?: () => void;
};

export default function ManuscriptGenerator({ project, accountReady, syncProject, adoptServerCopy, onRunChange, onResearch, onReview, onOriginality, onRefine, request, onRequestTaken }: Props) {
  const [capabilities, setCapabilities] = useState<OrchestraCapabilities>();
  const [run, setRun] = useState<OrchestraRun>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [length, setLength] = useState("standard");
  const [style, setStyle] = useState("");
  const latest = useRef(project);
  latest.current = project;
  const { id } = project;
  const active = isActive(run);
  const runId = run?.id;
  const adopted = useRef(0);

  // Adopt the saved project only when it is not older than the copy already adopted (late responses are ignored).
  const refreshProject = useCallback(async () => {
    const saved = await getStudioProject(id);
    if (!shouldAdopt(adopted.current, saved.version)) return;
    adopted.current = saved.version;
    adoptServerCopy(saved.project, saved.version);
  }, [adoptServerCopy, id]);

  useEffect(() => {
    if (!accountReady) return;
    const controller = new AbortController();
    void Promise.all([orchestraCapabilities(controller.signal), orchestraRuns(id, controller.signal)]).then(async ([config, stored]) => {
      if (controller.signal.aborted) return;
      setCapabilities(config);
      const last = latestWritingRun(stored);
      if (last) {
        const detail = await orchestraRun(id, last.id, controller.signal);
        // A run started while this lookup was in flight is newer: keep following it.
        if (!controller.signal.aborted) setRun(previous => previous && previous.id !== detail.id ? previous : mergeRun(previous, detail));
      }
    }).catch(failure => { if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Writing status is unavailable."); });
    return () => controller.abort();
  }, [accountReady, id]);

  // While the model is unreachable or busy, check again so writing becomes available after it reconnects.
  const modelStatus = capabilities?.model_status;
  useEffect(() => {
    if (!accountReady || !modelStatus || modelStatus === "ready") return;
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      void orchestraCapabilities(controller.signal).then(config => { if (!controller.signal.aborted) setCapabilities(config); })
        .catch(() => { /* keep the last known status */ });
    }, 30_000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, [accountReady, modelStatus]);

  useEffect(() => { onRunChange(run); }, [onRunChange, run]);

  useEffect(() => {
    if (!active || !runId) return;
    let timer: number;
    let cursor = -1;
    let stopped = false;
    let terminalRefreshFailures = 0;
    async function poll() {
      let next: OrchestraRun | undefined;
      try {
        next = await orchestraRun(id, runId!);
      } catch (failure) {
        if (!stopped) setError(failure instanceof Error ? failure.message : "Progress is temporarily unavailable.");
      }
      if (stopped) return;
      if (next) {
        const terminal = TERMINAL.has(next.status);
        // Sections are saved on the server as each step completes; show them as they arrive.
        if (next.cursor !== cursor || terminal) {
          try {
            await refreshProject();
            cursor = next.cursor;
            setError("");
          } catch {
            // The job state is still recorded below. A finished job is only shown as finished once its saved text has
            // been loaded (bounded), so the editor never shows a completed run beside stale sections.
            if (terminal && terminalRefreshFailures++ < 5) { timer = window.setTimeout(poll, 1500); return; }
            if (terminal) setError("The finished text could not be loaded. Reopen the project to see it.");
          }
        }
        if (stopped) return;
        setRun(current => mergeRun(current, next!));
        if (terminal) return;  // The effect stops polling once the run is no longer active.
      }
      timer = window.setTimeout(poll, 1500);
    }
    timer = window.setTimeout(poll, 600);
    // Returning to the tab checks at once instead of waiting for a throttled background timer.
    const wake = () => { if (document.visibilityState === "visible") { window.clearTimeout(timer); void poll(); } };
    document.addEventListener("visibilitychange", wake);
    return () => { stopped = true; window.clearTimeout(timer); document.removeEventListener("visibilitychange", wake); };
  }, [active, id, refreshProject, runId]);

  async function act(work: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try { await work(); } catch (failure) { setError(failure instanceof Error ? failure.message : "This action could not finish."); }
    finally { setBusy(false); }
  }

  // Length is a structured writing target (sentences and evidence per section); the evidence decides the result.
  const instructions = style.trim() ? `Writing style: ${style.trim()}` : "";
  const lengthTarget = (["concise", "standard", "detailed"].includes(length) ? length : "concise") as "concise" | "standard" | "detailed";
  const empty = project.sections.filter(section => !section.body.trim());
  const modelReachable = Boolean(capabilities?.model_transport) && capabilities?.model_status !== "unavailable";
  const canGenerate = accountReady && modelReachable && empty.length > 0 && !active && !busy;
  const progress = run ? sectionProgress(run) : undefined;
  const verification = project.verification;

  // A section action runs on the same job runner and progress display as full generation, one section at a time.
  const handled = useRef(0);
  useEffect(() => {
    if (!request || request.nonce === handled.current || active || busy) return;
    handled.current = request.nonce;
    onRequestTaken?.();
    void act(async () => {
      const version = await syncProject(latest.current);
      setRun(await startOrchestra(id, { version, task: "section_action", section_id: request.sectionId, action: request.action,
        replace: request.replace, ...(request.excerpt && { excerpt: request.excerpt }), instructions, venue: "article", length: lengthTarget }));
    });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request]);

  async function generate() {
    const version = await syncProject(latest.current);
    setRun(await startOrchestra(id, { version, task: "manuscript", instructions, venue: "article", prepare_matrix: true, length: lengthTarget }));
  }

  return <section className="studio-generator studio-stack" aria-label="Manuscript generation">
    <div className="studio-actions">
      <button className="studio-button studio-generate" type="button" disabled={!canGenerate} onClick={() => void act(generate)}>
        {project.sections.some(section => section.body.trim()) && empty.length ? "Write remaining sections" : "Generate Full Manuscript"}</button>
      {active && <button className="studio-button secondary" type="button" disabled={busy}
        onClick={() => void act(async () => setRun(await performRunAction(id, run!.id, "cancel")))}>Cancel</button>}
      {run && ["failed", "cancelled"].includes(run.status) && !RETRYABLE_STOP.has(run.reason ?? "") &&
        <button className="studio-button secondary" type="button" disabled={busy}
          onClick={() => void act(async () => setRun(await performRunAction(id, run.id, "retry")))}>Resume</button>}
      {run?.status === "completed" && onOriginality && (run.task === "manuscript" || run.task === "originality_revision") &&
        <button className="studio-button" type="button" onClick={onOriginality}>Originality report</button>}
      {run?.status === "completed" && onRefine && (run.task === "manuscript" || run.task === "originality_revision") &&
        <button className="studio-button secondary" type="button" onClick={onRefine}>Refine & Polish (optional)</button>}
      {run?.status === "completed" && <button className="studio-button secondary" type="button" onClick={onReview}>Review &amp; export</button>}
    </div>
    {!accountReady && <p role="status">Connect account storage to generate and save your manuscript.</p>}
    {capabilities && !capabilities.model_transport && <p role="status">AI writing is unavailable in this workspace. You can still write and export your manuscript.</p>}
    {capabilities?.model_transport && capabilities.model_status === "unavailable" && <p role="status">The AI writing model is not reachable right now.
      Your completed sections are saved, and writing can continue when it reconnects. You can still edit and export your manuscript.</p>}
    {capabilities?.model_status === "busy" && !active && <p role="status">The AI writing model is busy with another request. A new run may wait before it starts.</p>}
    {!project.sections.length && <p>Your outline is empty. Prepare your research first.</p>}
    {run && <div className="studio-progress" role="status" aria-live="polite">
      <strong>{progressLabel(run, project)}</strong>
      {progress && progress.total > 0 && run.task !== "section_action" && <span>{progress.done} of {progress.total} sections written</span>}
      {active && <progress aria-label="Sections written" value={progress?.done ?? 0} max={progress?.total || 1} />}
      {run.reason && run.status !== "completed" && <p>{friendlyReasons[run.reason] ?? "A step could not finish. Your completed sections are saved."}</p>}
      {run.reason === "indexed_evidence_required" && <button className="studio-button secondary" type="button" onClick={onResearch}>Find accessible sources</button>}
    </div>}
    {run?.status === "completed" && verification && <p className="studio-note">
      {verification.counts.Supported ?? 0} statements matched their sources
      {(verification.counts["Partially supported"] ?? 0) > 0 && ` · ${verification.counts["Partially supported"]} partly supported`}
      {(verification.revised?.length ?? 0) > 0 && ` · ${verification.revised!.length} corrected to match the source`}
      {verification.removed.length > 0 && ` · ${verification.removed.length} removed for lack of support`}
      {verification.emptySections.length > 0 && ` · ${verification.emptySections.length} sections need more evidence or your input`}.
    </p>}
    {run?.status === "completed" && project.originality?.status && <p className="studio-note" role="status">
      Originality check: {ORIGINALITY_STATUS[project.originality.status] ?? project.originality.status.replaceAll("_", " ")}
      {typeof project.originality.adjustedSimilarity === "number" && ` · ${project.originality.adjustedSimilarity}% textual similarity`}.</p>}
    {error && <p role="alert" className="studio-note">{error}</p>}
    <details className="studio-advanced"><summary>Writing settings</summary>
      <div className="studio-pair">
        <label>Manuscript length<select value={length} onChange={event => setLength(event.target.value)}>
          <option value="concise">Concise (about 1,000–1,500 words)</option><option value="standard">Standard (about 2,500–4,000 words)</option>
          <option value="detailed">Detailed (about 4,000–6,000 words)</option>
        </select><small>A target only: CiteWise writes what the indexed evidence supports and never pads.</small></label>
        <label>Writing style or focus<input maxLength={300} value={style} placeholder="For example, formal and accessible to clinicians"
          onChange={event => setStyle(event.target.value)} /></label>
      </div>
      {capabilities?.model_provider && <small>Writing model: {capabilities.model_provider === "Ollama" ? "Ollama on a private device" : capabilities.model_provider}</small>}
    </details>
  </section>;
}
