import { useEffect, useRef, useState } from "react";
import { paperFileUrl } from "../services/papersApi";
import type { Project } from "./model";
import { correctScientificIssue, decideScientificIssue, lookupIssueEvidence, orchestraRun, performRunAction, startOrchestra,
  type IssuePassage, type ManualCorrectionResult, type OrchestraRun } from "./orchestraApi";
import { isActive } from "./runSync";
import { attributionChanges, auditLabel, openScientificIssues, PROPOSAL_STATUS, ruleText, type CorrectionProposal,
  type ScientificIssue } from "./scientificIssues";
import { getStudioProject } from "./studioApi";

type Props = {
  project: Project; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void;
  /** Model-written proposals are experimental and off unless the server enables them. */
  aiCorrection?: boolean;
};
type Draft = { issue: ScientificIssue; text: string; sourceId: string; passages: IssuePassage[]; passageId: string;
  preview?: ManualCorrectionResult["preview"]; failed?: string[] };

const percent = (value: number | null | undefined) => typeof value === "number" ? `${value}%` : "not measured";
const pageOf = (locator: string) => /^\d+$/.test(locator) ? Number(locator) : null;

/** Scientific claims the evidence check flagged, reviewed apart from textual similarity. The author corrects a claim and its
 * citation, CiteWise checks the statement against the exact cited passage, and nothing changes until the author applies it. */
export default function ScientificReview({ project, accountReady, syncProject, adoptServerCopy, aiCorrection = false }: Props) {
  const [run, setRun] = useState<OrchestraRun>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [note, setNote] = useState<Record<string, string>>({});
  const [draft, setDraft] = useState<Draft>();
  const latest = useRef(project);
  latest.current = project;
  const { id } = project;
  const issues = openScientificIssues(project);
  const proposal = run?.artifacts?.find(row => row.role === "claim_correction")?.data as unknown as CorrectionProposal | undefined;
  const history = (project.corrections ?? []).slice(-8).reverse();
  const sources = project.candidates.filter(source => project.approved.includes(source.id) && source.paperId);
  const source = (sourceId: string) => project.candidates.find(row => row.id === sourceId);
  const title = (sourceId: string) => source(sourceId)?.title ?? "Approved source";
  const sectionTitle = (sectionId: string) => project.sections.find(row => row.id === sectionId)?.title ?? "Section";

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

  function pdfLink(sourceId: string, locator: string, label?: string) {
    const page = pageOf(locator);
    const paperId = source(sourceId)?.paperId;
    if (!page || !paperId) return <span>{label ?? `location ${locator}`}</span>;
    return <a href={`${paperFileUrl(paperId)}#page=${page}`} target="_blank" rel="noreferrer">{label ?? `Open PDF page ${page}`}</a>;
  }

  function startEdit(issue: ScientificIssue) {
    const sourceId = issue.sourceId && sources.some(row => row.id === issue.sourceId) ? issue.sourceId : sources[0]?.id ?? "";
    const passages = issue.reviewPassages.filter(row => row.source_id === sourceId).map(row => ({
      ...row, paper_id: source(row.source_id)?.paperId ?? "", page: pageOf(row.locator), text: row.quote }));
    setError(""); setNotice("");
    setDraft({ issue, text: issue.text, sourceId, passages, passageId: passages[0]?.passage_id ?? "" });
  }
  const findEvidence = () => act("evidence", async () => {
    if (!draft) return;
    const found = await lookupIssueEvidence(id, draft.issue.id, { source_id: draft.sourceId, text: draft.text.trim() });
    setDraft({ ...draft, passages: found.passages, passageId: found.passages[0]?.passage_id ?? "", preview: undefined, failed: undefined });
    if (!found.passages.length) setNotice("No passage of this source matches the statement. Rephrase it or choose another approved source.");
  });
  const submit = (apply: boolean) => act(apply ? "apply" : "check", async () => {
    if (!draft) return;
    const version = await syncProject(latest.current);
    const result = await correctScientificIssue(id, draft.issue.id, { version, claim_hash: draft.issue.claimHash, text: draft.text.trim(),
      source_id: draft.sourceId, passage_id: draft.passageId, apply });
    if (result.status === "ready") { setDraft({ ...draft, preview: result.preview, failed: undefined }); return; }
    await refresh();
    if (result.status === "evidence_check_failed") {
      setDraft({ ...draft, preview: undefined, failed: result.rules ?? [] });
      return;
    }
    setDraft(undefined);
    setNotice(`Correction applied and saved as a new manuscript version. ${result.scientific?.open ?? 0} scientific ` +
      `issue${result.scientific?.open === 1 ? "" : "s"} remain. Similarity rechecked: ${result.originality
        ? `${percent(result.originality.adjusted_similarity)}, ${result.originality.open_issues} open similarity issues` : "not available"}.`);
  });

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
    setNotice("Recorded as your acknowledgement that you checked this claim. It is not an independent verification.");
  });

  if (!issues.length && !proposal && !notice && !history.length) return null;
  const changes = proposal ? attributionChanges(proposal) : [];
  const chosen = draft?.passages.find(row => row.passage_id === draft.passageId);

  return <section className="studio-originality-scientific" aria-labelledby="scientific-title">
    <h3 id="scientific-title">Scientific claims to review</h3>
    <p className="studio-muted">The evidence check could not tie these statements to their approved sources. They are reviewed separately from
      textual similarity: dismissing a similarity match does not resolve them, and final formatting waits until each is corrected or kept by you.</p>
    {error && <p role="alert" className="studio-note">{error}</p>}
    {notice && <p role="status" className="studio-note">{notice}</p>}
    {run && isActive(run) && <p role="status" className="studio-originality-progress"><span className="studio-spinner" aria-hidden="true" />
      Checking approved sources and verifying a proposal…</p>}

    {proposal && !isActive(run) && <article className="studio-originality-compare" aria-label="Proposed correction">
      {proposal.status === "proposed" ? <>
        <div><h4>Current claim</h4><blockquote>{proposal.before}</blockquote></div>
        <div><h4>Proposed correction (experimental)</h4><blockquote>{proposal.after}</blockquote></div>
        <div className="studio-originality-compare-foot">
          <p><strong>Evidence</strong> · {proposal.verification?.status === "Supported" ? "the verifier found the proposal supported by the cited passage" : proposal.verification?.status}</p>
          {proposal.citations?.map(row => <blockquote key={row.passage_id}>{row.quote}<small>{row.title || title(row.source_id)} · {pdfLink(row.source_id, row.locator)}</small></blockquote>)}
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
        <h4>Flagged claim · {sectionTitle(issue.sectionId)}</h4>
        <blockquote>{issue.text}</blockquote>
        <small>Cited source: {issue.sourceId ? title(issue.sourceId) : "none"} · {issue.rules.map(ruleText).join("; ")}</small>
        {issue.reviewPassages.length > 0 && <h4>What the approved source says</h4>}
        {issue.reviewPassages.map(item => <blockquote key={item.passage_id + item.quote}>{item.quote}
          <small>{title(item.source_id)} · {pdfLink(item.source_id, item.locator)}</small></blockquote>)}

        {draft?.issue.id === issue.id ? <form className="studio-correction" aria-label="Correct this claim" onSubmit={event => { event.preventDefault(); void submit(false); }}>
          <label>Corrected statement
            <textarea rows={3} maxLength={600} value={draft.text}
              onChange={event => setDraft({ ...draft, text: event.target.value, preview: undefined, failed: undefined })} /></label>
          <label>Cite approved source
            <select value={draft.sourceId} onChange={event => setDraft({ ...draft, sourceId: event.target.value, passages: [], passageId: "", preview: undefined, failed: undefined })}>
              {sources.map(row => <option key={row.id} value={row.id}>{row.title}</option>)}
            </select></label>
          <div className="studio-actions">
            <button type="button" className="studio-button secondary" disabled={Boolean(busy) || !draft.text.trim() || !draft.sourceId}
              onClick={() => void findEvidence()}>{busy === "evidence" ? "Searching…" : "Find supporting passages"}</button>
          </div>
          {draft.passages.length > 0 && <fieldset><legend>Supporting passage</legend>
            {draft.passages.map(row => <label key={row.passage_id} className="studio-correction-passage">
              <input type="radio" name={`passage-${issue.id}`} checked={draft.passageId === row.passage_id}
                onChange={() => setDraft({ ...draft, passageId: row.passage_id, preview: undefined, failed: undefined })} />
              <span>{row.quote}<small>{pdfLink(draft.sourceId, row.locator)}</small></span></label>)}
          </fieldset>}
          {draft.failed && <div role="alert" className="studio-note">
            <p>Not applied: {draft.failed.map(ruleText).join("; ")}. The claim is unchanged and still open.</p>
            {chosen && <p className="studio-muted">Compare with the passage on {pdfLink(draft.sourceId, chosen.locator, `page ${chosen.page ?? chosen.locator}`)}.</p>}
          </div>}
          {draft.preview && <div className="studio-originality-compare" aria-label="Resulting manuscript version">
            <div><h4>Current section</h4><blockquote>{draft.preview.sectionBefore}</blockquote></div>
            <div><h4>Section after correction</h4><blockquote>{draft.preview.sectionAfter}</blockquote></div>
            <div className="studio-originality-compare-foot">
              <p><strong>Evidence rules passed</strong> for the cited passage. This is an automated evidence check, not an independent
                scientific review.</p>
              {draft.preview.citations.map(row => <blockquote key={row.passage_id}>{row.quote}<small>{title(row.source_id)} · {pdfLink(row.source_id, row.locator)}</small></blockquote>)}
            </div>
          </div>}
          <div className="studio-actions">
            {draft.preview
              ? <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => void submit(true)}>
                {busy === "apply" ? "Applying…" : "Apply correction"}</button>
              : <button type="submit" className="studio-button" disabled={!accountReady || Boolean(busy) || !draft.passageId || !draft.text.trim()}>
                {busy === "check" ? "Checking…" : "Check against the passage"}</button>}
            <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => setDraft(undefined)}>Discard</button>
          </div>
          <p className="studio-muted">Applying saves a new manuscript version, keeps the previous section in Versions and rechecks similarity.</p>
        </form> : <div className="studio-actions">
          <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy) || isActive(run) || !sources.length}
            onClick={() => startEdit(issue)}>Correct this claim</button>
          {aiCorrection && <button type="button" className="studio-button secondary" disabled={!accountReady || Boolean(busy) || isActive(run)}
            onClick={() => void propose(issue.sectionId, issue.claimId)}>{busy === "propose" ? "Starting…" : "Propose a correction (experimental)"}</button>}
        </div>}
        {draft?.issue.id !== issue.id && <div className="studio-actions">
          <input aria-label="What you checked in the source" placeholder="What you checked, for example page 15 of the source" maxLength={600}
            value={note[issue.id] ?? ""} onChange={event => setNote({ ...note, [issue.id]: event.target.value })} />
          <button type="button" className="studio-button secondary" disabled={!accountReady || Boolean(busy) || (note[issue.id] ?? "").trim().length < 12}
            onClick={() => void confirm(issue.id)}>Keep claim as checked</button>
        </div>}
      </li>)}
    </ul>
    {history.length > 0 && <details className="studio-advanced"><summary>Correction history ({history.length})</summary>
      <ul className="studio-correction-history">{history.map(row => <li key={row.id}>
        <strong>{auditLabel(row)}</strong> <small>{new Date(row.date).toLocaleString()} · {sectionTitle(row.sectionId)}</small>
        {row.after && row.after !== row.before ? <small>“{row.before}” → “{row.after}”</small> : <small>“{row.before}”</small>}
        {row.citations?.map(cite => <small key={cite.passage_id}>Cited: {title(cite.source_id)} · {pdfLink(cite.source_id, cite.locator)}</small>)}
        {row.rules?.length ? <small>Rules: {row.rules.map(ruleText).join("; ")}</small> : null}
        {row.note && <small>Note: {row.note}</small>}
        {row.evidenceRecheck && <small>Evidence recheck after applying: {row.evidenceRecheck.status}</small>}
        {row.sectionBefore && <details><summary>Previous section text</summary><blockquote>{row.sectionBefore}</blockquote></details>}
      </li>)}</ul>
    </details>}
  </section>;
}
