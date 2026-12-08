import { useEffect, useRef, useState } from "react";
import type { Project } from "./model";
import { decideScientificIssue, orchestraRun, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { isActive } from "./runSync";
import { attributionChanges, openScientificIssues, PROPOSAL_STATUS, ruleText, type CorrectionProposal } from "./scientificIssues";
import { getStudioProject } from "./studioApi";

type Props = {
  project: Project; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void;
};

const percent = (value: number | null | undefined) => typeof value === "number" ? `${value}%` : "not measured";

/** Scientific claims the evidence check flagged. Corrections are proposed from approved sources and applied only after approval. */
export default function ScientificReview({ project, accountReady, syncProject, adoptServerCopy }: Props) {
  const [run, setRun] = useState<OrchestraRun>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [note, setNote] = useState<Record<string, string>>({});
  const latest = useRef(project);
  latest.current = project;
  const { id } = project;
  const issues = openScientificIssues(project);
  const proposal = run?.artifacts?.find(row => row.role === "claim_correction")?.data as unknown as CorrectionProposal | undefined;
  const history = (project.corrections ?? []).slice(-6).reverse();

  useEffect(() => {
    if (!run || !isActive(run)) return;
    let stopped = false;
    const timer = window.setTimeout(async () => {
      try { const next = await orchestraRun(id, run.id); if (!stopped) setRun(next); }
      catch (failure) { if (!stopped) setError(failure instanceof Error ? failure.message : "Progress is temporarily unavailable."); }
    }, 1500);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [run, id]);

  async function act(name: string, work: () => Promise<void>) {
    setBusy(name); setError(""); setNotice("");
    try { await work(); } catch (failure) { setError(failure instanceof Error ? failure.message : "This action could not be completed."); }
    finally { setBusy(""); }
  }
  async function refresh() {
    const saved = await getStudioProject(id);
    adoptServerCopy(saved.project, saved.version);
  }

  const propose = (sectionId: string, claimId: string) => act("propose", async () => {
    const version = await syncProject(latest.current);
    setRun(await startOrchestra(id, { version, task: "claim_correction", section_id: sectionId, claim_id: claimId, instructions: "", venue: "article" }));
  });
  const decide = (decision: "accepted" | "rejected") => act(decision, async () => {
    if (!run) return;
    const result = await performRunAction(id, run.id, "review", { version: run.project_version, decision }) as OrchestraRun & {
      correction?: { status: string; evidence_recheck?: { status: string }; scientific?: { open: number };
        originality?: { status: string; adjusted_similarity: number | null } | null } };
    await refresh();
    setRun(undefined);
    const outcome = result.correction;
    if (outcome?.status === "applied") {
      setNotice(`Correction applied. Evidence recheck ${outcome.evidence_recheck?.status ?? "not run"}; ` +
        `${outcome.scientific?.open ?? 0} scientific issues remain; similarity ${outcome.originality
          ? `${percent(outcome.originality.adjusted_similarity)} (${outcome.originality.status.replaceAll("_", " ")})` : "not rechecked"}.`);
    } else if (outcome?.status === "rejected") setNotice("Proposal rejected. The claim was not changed.");
  });
  const confirm = (issueId: string) => act("confirm", async () => {
    const version = await syncProject(latest.current);
    await decideScientificIssue(id, issueId, { version, decision: "author_confirmed", note: (note[issueId] ?? "").trim() });
    await refresh();
    setNotice("Recorded that you checked this claim against its source.");
  });

  if (!issues.length && !proposal && !notice && !history.length) return null;
  const title = (sourceId: string) => project.candidates.find(source => source.id === sourceId)?.title ?? "Approved source";
  const changes = proposal ? attributionChanges(proposal) : [];

  return <section className="studio-originality-scientific" aria-labelledby="scientific-title">
    <h3 id="scientific-title">Scientific claims to review</h3>
    <p className="studio-muted">The evidence check could not tie these statements to their approved sources. They are reviewed separately from
      textual similarity: dismissing a similarity match does not resolve them, and final formatting waits until each is corrected or confirmed by you.</p>
    {error && <p role="alert" className="studio-note">{error}</p>}
    {notice && <p role="status" className="studio-note">{notice}</p>}
    {run && isActive(run) && <p role="status" className="studio-originality-progress"><span className="studio-spinner" aria-hidden="true" />
      Checking approved sources and verifying a proposal…</p>}

    {proposal && !isActive(run) && <article className="studio-originality-compare" aria-label="Proposed correction">
      {proposal.status === "proposed" ? <>
        <div><h4>Current claim</h4><blockquote>{proposal.before}</blockquote></div>
        <div><h4>Proposed correction</h4><blockquote>{proposal.after}</blockquote></div>
        <div className="studio-originality-compare-foot">
          <p><strong>Evidence</strong> · {proposal.verification?.status === "Supported" ? "the verifier found the proposal supported by the cited passage" : proposal.verification?.status}</p>
          {proposal.citations?.map(row => <blockquote key={row.passage_id}>{row.quote}<small>{row.title || title(row.source_id)} · location {row.locator}</small></blockquote>)}
          <h4>Scientific attribution</h4>
          {changes.length ? <ul>{changes.map(row => <li key={row.label}>{row.label}: {row.before} → {row.after}</li>)}</ul>
            : <p className="studio-muted">No change in the methods, values or source location named.</p>}
          <h4>Textual overlap</h4>
          <p>{proposal.overlap ? `Similarity ${percent(proposal.overlap.similarity_before)} → ${percent(proposal.overlap.similarity_after)}; ` +
            `open similarity issues ${proposal.overlap.open_issues_before} → ${proposal.overlap.open_issues_after}` : "Not measured for this proposal."}</p>
          <div className="studio-actions">
            <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => void decide("accepted")}>
              {busy === "accepted" ? "Applying…" : "Approve and apply"}</button>
            <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void decide("rejected")}>Reject</button>
          </div>
          <p className="studio-muted">Applying keeps the previous section in Versions and rechecks evidence and similarity.</p>
        </div>
      </> : <div className="studio-originality-compare-foot">
        <p>{PROPOSAL_STATUS[proposal.status] ?? `No correction proposed (${proposal.status.replaceAll("_", " ")}).`}</p>
        <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void decide("rejected")}>Close</button>
      </div>}
    </article>}

    <ul className="studio-originality-sources">
      {issues.map(issue => <li key={issue.id}>
        <blockquote>{issue.text}</blockquote>
        <small>{project.sections.find(row => row.id === issue.sectionId)?.title ?? "Section"} · {issue.rules.map(ruleText).join("; ")}</small>
        {issue.reviewPassages.map(item => <blockquote key={item.passage_id + item.quote}>{item.quote}
          <small>{title(item.source_id)} · location {item.locator}</small></blockquote>)}
        <div className="studio-actions">
          <button type="button" className="studio-button secondary" disabled={!accountReady || Boolean(busy) || isActive(run)}
            onClick={() => void propose(issue.sectionId, issue.claimId)}>{busy === "propose" ? "Starting…" : "Propose a correction"}</button>
          <input aria-label="What you checked in the source" placeholder="What you checked, for example page 15 of the source" maxLength={600}
            value={note[issue.id] ?? ""} onChange={event => setNote({ ...note, [issue.id]: event.target.value })} />
          <button type="button" className="studio-button secondary" disabled={!accountReady || Boolean(busy) || (note[issue.id] ?? "").trim().length < 12}
            onClick={() => void confirm(issue.id)}>Keep claim as checked</button>
        </div>
      </li>)}
    </ul>
    {history.length > 0 && <details className="studio-advanced"><summary>Correction history ({history.length})</summary>
      <ul>{history.map(row => <li key={row.id}>{new Date(row.date).toLocaleString()} · {row.status.replaceAll("_", " ")}
        {row.after && row.after !== row.before ? <small> “{row.before}” → “{row.after}”</small> : <small> “{row.before}”</small>}
        {row.note && <small> Note: {row.note}</small>}
        {row.evidenceRecheck && <small> Evidence recheck {row.evidenceRecheck.status}</small>}</li>)}</ul>
    </details>}
  </section>;
}
