import { useEffect, useRef, useState } from "react";
import type { Project } from "./model";
import { orchestraRun, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { isActive } from "./runSync";
import { getStudioProject } from "./studioApi";
import { rewriteReason } from "./rewriteReasons";

export type RewriteProposal = {
  section_id: string; section_title: string; passage_before: string; passage_after: string;
  citations: { alias: string; title: string; page: number | null; section: string | null; quote: string }[];
};
export type RewriteResult = {
  accepted: boolean; reason: string; proposal?: RewriteProposal; claims_preserved?: number;
  matched_words_before?: number; matched_words_after?: number; open_issues_before?: number; open_issues_after?: number;
  similarity_before?: number | null; similarity_after?: number | null;
};

const percent = (value?: number | null) => typeof value === "number" ? `${value.toFixed(1)}%` : "–";

type Props = {
  project: Project; sectionId: string; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onApplied: () => void; onEdit: () => void; onClose: () => void;
};

/** One evidence-grounded rewrite of a flagged passage: checked first, shown beside the current text, applied only on approval. */
export default function SectionRewrite({ project, sectionId, accountReady, syncProject, adoptServerCopy, onApplied, onEdit, onClose }: Props) {
  const [run, setRun] = useState<OrchestraRun>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const latest = useRef(project);
  latest.current = project;
  const result = run?.artifacts?.find(row => row.role === "originality_rewrite")?.data as unknown as RewriteResult | undefined;
  const proposal = result?.accepted ? result.proposal : undefined;

  useEffect(() => {
    if (!run || !isActive(run)) return;
    let stopped = false;
    const timer = window.setTimeout(async () => {
      try { const next = await orchestraRun(project.id, run.id); if (!stopped) setRun(next); }
      catch (failure) { if (!stopped) setError(failure instanceof Error ? failure.message : "Progress is temporarily unavailable."); }
    }, 1500);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [run, project.id]);

  async function act(name: string, work: () => Promise<void>) {
    setBusy(name); setError("");
    try { await work(); } catch (failure) { setError(failure instanceof Error ? failure.message : "This action could not be completed."); }
    finally { setBusy(""); }
  }
  const request = () => act("request", async () => {
    const version = await syncProject(latest.current);
    setRun(await startOrchestra(project.id, { version, task: "originality_rewrite", section_id: sectionId, instructions: "", venue: "article" }));
  });
  const decide = (decision: "accepted" | "rejected") => act(decision, async () => {
    if (!run) return;
    await performRunAction(project.id, run.id, "review", { version: run.project_version, decision });
    const saved = await getStudioProject(project.id);
    adoptServerCopy(saved.project, saved.version);
    setRun(undefined);
    if (decision === "accepted") onApplied(); else onClose();
  });

  const failedRun = run && (run.status === "failed" || run.status === "cancelled");
  return <section className="studio-rewrite" aria-label="Suggested rewrite">
    {error && <p role="alert" className="studio-note">{error} Your text is unchanged.</p>}
    {!run && <div className="studio-actions">
      <p className="studio-muted">CiteWise rewrites the flagged statements from their approved source passages, verifies every statement and
        rechecks similarity. Nothing changes until you apply it.</p>
      <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => void request()}>
        {busy === "request" ? "Starting…" : "Suggest a rewrite"}</button>
      <button type="button" className="studio-button secondary" onClick={onClose}>Cancel</button>
    </div>}
    {run && isActive(run) && <p role="status" className="studio-originality-progress"><span className="studio-spinner" aria-hidden="true" />
      Writing from the cited evidence, verifying citations and rechecking similarity…</p>}
    {failedRun && <div className="studio-originality-compare-foot" role="status">
      <p><strong>Unable to verify.</strong> The rewrite could not be completed ({(run.reason ?? "unavailable").replaceAll("_", " ")}). Your text is unchanged.</p>
      <div className="studio-actions">
        <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => { setRun(undefined); void request(); }}>Try again</button>
        <button type="button" className="studio-button secondary" onClick={onEdit}>Edit manually</button>
      </div>
    </div>}
    {run && run.status === "awaiting_review" && result && !proposal && <div className="studio-originality-compare-foot" role="status">
      <p><strong>Revision required.</strong> No replacement is offered: {rewriteReason(result.reason)} Your text is unchanged.</p>
      <div className="studio-actions">
        <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)}
          onClick={() => void act("retry", async () => { await performRunAction(project.id, run.id, "review", { version: run.project_version, decision: "rejected" }); setRun(undefined); await request(); })}>Try again</button>
        <button type="button" className="studio-button secondary" onClick={onEdit}>Edit manually</button>
        <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void decide("rejected")}>Close</button>
      </div>
    </div>}
    {run && run.status === "awaiting_review" && proposal && result && <article className="studio-originality-compare" aria-label="Current and suggested text">
      <div><h4>Current text</h4><blockquote>{proposal.passage_before}</blockquote></div>
      <div><h4>Suggested replacement (not applied)</h4><blockquote>{proposal.passage_after}</blockquote></div>
      <div className="studio-originality-compare-foot">
        <p><strong>Passed checks</strong> · every statement verified against the cited passages · {result.claims_preserved ?? 0} statement
          {result.claims_preserved === 1 ? "" : "s"} preserved</p>
        <dl className="studio-plagiarism-stats">
          <div><dt>Matching words</dt><dd>{result.matched_words_before} → {result.matched_words_after}</dd></div>
          <div><dt>Open similarity issues</dt><dd>{result.open_issues_before} → {result.open_issues_after}</dd></div>
          <div><dt>Similarity</dt><dd>{percent(result.similarity_before)} → {percent(result.similarity_after)}</dd></div>
        </dl>
        <h4>Supporting evidence</h4>
        {proposal.citations.map(row => <blockquote key={row.alias}>{row.quote}
          <small>{[row.title, row.page ? `page ${row.page}` : null, row.section].filter(Boolean).join(" · ")}</small></blockquote>)}
        <div className="studio-actions">
          <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => void decide("accepted")}>
            {busy === "accepted" ? "Applying…" : "Apply replacement"}</button>
          <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void decide("rejected")}>Keep current text</button>
          <button type="button" className="studio-button secondary" onClick={onEdit}>Edit manually</button>
        </div>
        <p className="studio-muted">Applying keeps your current version in the section history and rechecks similarity. A lower similarity
          is not proof that the text is original.</p>
      </div>
    </article>}
  </section>;
}
