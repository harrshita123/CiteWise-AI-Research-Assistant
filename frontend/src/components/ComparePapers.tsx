import { serverTime } from "../utils/serverTime";
import { useRef, useState } from "react";
import { comparePapers, type CompareResult } from "../services/researchApi";
import { paperFileUrl, paperTitle, type Paper } from "../services/papersApi";

const STATUS: Record<string, string> = {
  answered: "Answered from the selected papers", partially_supported: "Partly answered",
  contradictory_evidence: "The papers disagree", insufficient_evidence: "Not established by the selected papers",
};

const REASON: Record<string, string> = {
  pooled_across_studies: "Combines results across studies",
  misattributed_study: "Credited to a study whose passage does not support it",
};

/** Ask one question across two to four Library papers. Each statement names its study and links to its page. */
export default function ComparePapers({ papers, currentPaperId }: { papers: Paper[]; currentPaperId: string }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [selected, setSelected] = useState<string[]>(currentPaperId ? [currentPaperId] : []);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<CompareResult>();
  const ready = papers.filter(paper => paper.status === "ready");
  if (ready.length < 2) return null;
  const toggle = (id: string) => setSelected(current => current.includes(id) ? current.filter(item => item !== id)
    : current.length < 4 ? [...current, id] : current);
  const readable = (text: string) => text.split(/(\[c\d+-\d+\])/g).map((piece, position) => {
    if (!/^\[c\d+-\d+\]$/.test(piece)) return piece;
    const id = piece.slice(1, -1);
    const index = result?.sources.findIndex(row => row.id === id) ?? -1;
    return index < 0 ? null : <a className="answer-citation" href={`#compare-source-${index}`} key={position}>[{index + 1}]</a>;
  });
  async function ask() {
    setBusy(true); setError(""); setResult(undefined);
    try { setResult(await comparePapers(selected, question.trim())); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "The papers could not be compared."); }
    finally { setBusy(false); }
  }
  return <>
    <button type="button" className="research-compare-trigger" aria-haspopup="dialog"
      onClick={() => dialogRef.current?.showModal()}>Compare papers</button>
    <dialog className="research-compare-dialog" ref={dialogRef} aria-labelledby="research-compare-title">
      <header><h2 id="research-compare-title">Ask across papers</h2>
        <button type="button" onClick={() => dialogRef.current?.close()}>Close</button></header>
    <fieldset disabled={busy}>
      <legend>Choose two to four papers</legend>
      {ready.map(paper => <label key={paper.id}><input type="checkbox" checked={selected.includes(paper.id)}
        disabled={!selected.includes(paper.id) && selected.length >= 4} onChange={() => toggle(paper.id)} />{paperTitle(paper)}</label>)}
    </fieldset>
    <label className="research-compare-question">Question
      <textarea rows={2} maxLength={1000} value={question} disabled={busy} onChange={event => setQuestion(event.target.value)}
        placeholder="For example: How do the study designs and populations differ?" /></label>
    <button type="button" className="primary-button small" disabled={busy || selected.length < 2 || !question.trim()} onClick={() => void ask()}>
      {busy ? "Comparing papers…" : "Compare papers"}</button>
    {error && <p className="form-error" role="alert">{error}</p>}
    {result && <article className="research-compare-result" aria-live="polite">
      <small>{STATUS[result.status] ?? "Answer"} · each statement is checked against its own study</small>
      {result.saved_at && <small>Saved comparison from {new Date(serverTime(result.saved_at)).toLocaleString()}, every statement checked · reopened, no new AI call</small>}
      {(result.answer ?? "").split(/\n{2,}/).map((paragraph, index) => <p key={index}>{readable(paragraph)}</p>)}
      <ul className="research-compare-papers">{result.papers.map((paper, index) => <li key={paper.paper_id}>
        <strong>{paper.label}</strong> <span>{paper.document_name}</span>
        <small>{paper.addressed ? "Used in this answer" : paper.passages ? "Retrieved passages do not address the question" : "No related passages found"}</small>
        {result.sources.map((row, sourceIndex) => row.id.startsWith(`c${index + 1}-`) && <blockquote key={row.id} id={`compare-source-${sourceIndex}`}>
          [{sourceIndex + 1}] “{row.highlight_text}” <a href={`${paperFileUrl(paper.paper_id)}#page=${row.page_number}`} target="_blank" rel="noopener noreferrer">Page {row.page_number}</a>
        </blockquote>)}
      </li>)}</ul>
      {result.claims.some(claim => claim.status !== "supported") && <details><summary>Statements not included</summary>
        <ul>{result.claims.filter(claim => claim.status !== "supported" && claim.status !== "partially_supported").map((claim, index) =>
          <li key={index}>{claim.text} <small>{REASON[claim.reason_code ?? ""] ?? "Not supported by the cited passage"}</small></li>)}</ul>
      </details>}
    </article>}
    </dialog>
  </>;
}
