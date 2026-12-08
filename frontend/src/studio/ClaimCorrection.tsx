import { useRef, useState } from "react";
import { paperFileUrl } from "../services/papersApi";
import type { Project } from "./model";
import { lookupCorrectionEvidence, submitCorrection, type CorrectionTarget, type IssuePassage, type ManualCorrectionResult } from "./orchestraApi";
import { ruleText } from "./scientificIssues";
import { getStudioProject } from "./studioApi";

export type CorrectionClaim = { id: string; hash: string; text: string; sourceId?: string };
type Props = {
  project: Project; target: CorrectionTarget; claim: CorrectionClaim; passages: { passage_id: string; source_id: string; locator: string; quote: string }[];
  accountReady: boolean; syncProject: (project: Project) => Promise<number>; adoptServerCopy: (project: Project, version: number) => void;
  onApplied: (result: ManualCorrectionResult) => void; onCancel: () => void;
};

const pageOf = (locator: string) => /^\d+$/.test(locator) ? Number(locator) : null;

/** The author rewrites one cited statement and chooses its supporting passage. CiteWise checks the statement against that
 * exact passage with the deterministic evidence rules and shows the resulting section; nothing changes until Apply. */
export default function ClaimCorrection({ project, target, claim, passages: initial, accountReady, syncProject, adoptServerCopy, onApplied, onCancel }: Props) {
  const sources = project.candidates.filter(source => project.approved.includes(source.id) && source.paperId);
  const startSource = claim.sourceId && sources.some(row => row.id === claim.sourceId) ? claim.sourceId : sources[0]?.id ?? "";
  const toPassage = (row: Props["passages"][number]): IssuePassage => ({ ...row, paper_id: "", page: pageOf(row.locator), text: row.quote });
  const [text, setText] = useState(claim.text);
  const [sourceId, setSourceId] = useState(startSource);
  const [passages, setPassages] = useState<IssuePassage[]>(initial.filter(row => row.source_id === startSource).map(toPassage));
  const [passageId, setPassageId] = useState(initial.find(row => row.source_id === startSource)?.passage_id ?? "");
  const [preview, setPreview] = useState<ManualCorrectionResult["preview"]>();
  const [failed, setFailed] = useState<string[]>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const latest = useRef(project);
  latest.current = project;
  const title = (id: string) => project.candidates.find(row => row.id === id)?.title ?? "Approved source";
  const chosen = passages.find(row => row.passage_id === passageId);
  const reset = () => { setPreview(undefined); setFailed(undefined); };

  function pdfLink(locator: string, label?: string) {
    const page = pageOf(locator);
    const paperId = project.candidates.find(row => row.id === sourceId)?.paperId;
    if (!page || !paperId) return <span>{label ?? `location ${locator}`}</span>;
    return <a href={`${paperFileUrl(paperId)}#page=${page}`} target="_blank" rel="noreferrer">{label ?? `Open PDF page ${page}`}</a>;
  }
  async function act(name: string, work: () => Promise<void>) {
    setBusy(name); setError(""); setNotice("");
    try { await work(); } catch (failure) { setError(failure instanceof Error ? failure.message : "This action could not be completed."); }
    finally { setBusy(""); }
  }
  const findEvidence = () => act("evidence", async () => {
    const found = await lookupCorrectionEvidence(project.id, target, { source_id: sourceId, text: text.trim() });
    setPassages(found.passages);
    setPassageId(found.passages[0]?.passage_id ?? "");
    reset();
    if (!found.passages.length) setNotice("No passage of this source matches the statement. Rephrase it or choose another approved source.");
  });
  const submit = (apply: boolean) => act(apply ? "apply" : "check", async () => {
    const version = await syncProject(latest.current);
    const result = await submitCorrection(project.id, target, { version, claim_hash: claim.hash, text: text.trim(),
      source_id: sourceId, passage_id: passageId, apply });
    if (result.status === "ready") { setPreview(result.preview); setFailed(undefined); return; }
    const saved = await getStudioProject(project.id);
    adoptServerCopy(saved.project, saved.version);
    if (result.status === "evidence_check_failed") { setPreview(undefined); setFailed(result.rules ?? []); return; }
    onApplied(result);
  });

  return <form className="studio-correction" aria-label="Correct this statement" onSubmit={event => { event.preventDefault(); void submit(false); }}>
    {error && <p role="alert" className="studio-note">{error}</p>}
    {notice && <p role="status" className="studio-note">{notice}</p>}
    <label>Corrected statement
      <textarea rows={3} maxLength={600} value={text} onChange={event => { setText(event.target.value); reset(); }} /></label>
    <label>Cite approved source
      <select value={sourceId} onChange={event => { setSourceId(event.target.value); setPassages([]); setPassageId(""); reset(); }}>
        {sources.map(row => <option key={row.id} value={row.id}>{row.title}</option>)}
      </select></label>
    <div className="studio-actions">
      <button type="button" className="studio-button secondary" disabled={Boolean(busy) || !text.trim() || !sourceId}
        onClick={() => void findEvidence()}>{busy === "evidence" ? "Searching…" : "Find supporting passages"}</button>
    </div>
    {passages.length > 0 && <fieldset><legend>Supporting passage</legend>
      {passages.map(row => <label key={row.passage_id} className="studio-correction-passage">
        <input type="radio" name={`passage-${claim.id}`} checked={passageId === row.passage_id} onChange={() => { setPassageId(row.passage_id); reset(); }} />
        <span>{row.quote}<small>{title(sourceId)} · {pdfLink(row.locator)}</small></span></label>)}
    </fieldset>}
    {failed && <div role="alert" className="studio-note">
      <p>Not applied: {failed.map(ruleText).join("; ")}. The statement is unchanged.</p>
      {chosen && <p className="studio-muted">Compare with the passage on {pdfLink(chosen.locator, `page ${chosen.page ?? chosen.locator}`)}.</p>}
    </div>}
    {preview && <div className="studio-originality-compare" aria-label="Resulting manuscript version">
      <div><h4>Current section</h4><blockquote>{preview.sectionBefore}</blockquote></div>
      <div><h4>Section after correction</h4><blockquote>{preview.sectionAfter}</blockquote></div>
      <div className="studio-originality-compare-foot">
        <p><strong>Evidence rules passed</strong> for the cited passage. This is an automated evidence check, not an independent scientific review.</p>
        {preview.citations.map(row => <blockquote key={row.passage_id}>{row.quote}<small>{title(row.source_id)} · {pdfLink(row.locator)}</small></blockquote>)}
      </div>
    </div>}
    <div className="studio-actions">
      {preview
        ? <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => void submit(true)}>
          {busy === "apply" ? "Applying…" : "Apply correction"}</button>
        : <button type="submit" className="studio-button" disabled={!accountReady || Boolean(busy) || !passageId || !text.trim()}>
          {busy === "check" ? "Checking…" : "Check against the passage"}</button>}
      <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={onCancel}>Discard</button>
    </div>
    <p className="studio-muted">Applying saves a new manuscript version, keeps the previous section in Versions and rechecks similarity.</p>
  </form>;
}
