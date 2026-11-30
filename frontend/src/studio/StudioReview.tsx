import { useEffect, useState } from "react";
import { manuscriptMarkdown, sectionStatus, type Project } from "./model";
import LiteratureMatrix from "./LiteratureMatrix";
import FigurePanel from "./FigurePanel";
import SuggestedVisuals from "./SuggestedVisuals";
import { orchestraCapabilities, orchestraExport, orchestraRun, orchestraRuns, startOrchestra,
  type OrchestraCapabilities, type OrchestraFigure, type OrchestraRun, type OrchestraVenue, UnverifiedReferencesError,
  type UnverifiedReference } from "./orchestraApi";
import { retryPublicationVerification } from "../services/papersApi";
import { friendlyReasons } from "./ManuscriptGenerator";
import { getStudioProject } from "./studioApi";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; onWrite: () => void; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>; adoptServerCopy: (project: Project, version: number) => void;
};

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function StudioReview({ project, update, onWrite, accountReady, syncProject, adoptServerCopy }: Props) {
  const [capabilities, setCapabilities] = useState<OrchestraCapabilities>();
  const [figures, setFigures] = useState<OrchestraRun[]>([]);
  const [verifyRun, setVerifyRun] = useState<OrchestraRun>();
  const [venue, setVenue] = useState<OrchestraVenue>("article");
  const [style, setStyle] = useState<"numeric" | "none">("numeric");
  const [includeFigures, setIncludeFigures] = useState(true);
  // The disclosure only states author review once the author has confirmed it.
  const [authorReviewed, setAuthorReviewed] = useState(false);
  const [figurePreset, setFigurePreset] = useState<OrchestraFigure>();
  const [blocked, setBlocked] = useState<{ format: "docx" | "latex" | "bibtex" | "archive" | "pdf"; references: UnverifiedReference[] }>();
  const [recheck, setRecheck] = useState<Record<string, string>>({});
  const [disclosureBase, setDisclosure] = useState("This manuscript was drafted with AI assistance in CiteWise from the cited open-access sources.");
  const disclosure = authorReviewed ? `${disclosureBase.trim()} The author reviewed and edited the content.` : disclosureBase;
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");

  const bodies = new Map(project.sections.map(section => [section.id, section.body]));
  const live = project.claims.filter(claim => claim.text && bodies.get(claim.sectionId ?? "")?.includes(claim.text));
  const unchecked = live.filter(claim => claim.status === "Not checked" && claim.passageId);
  const partial = live.filter(claim => claim.status === "Partially supported");
  const flagged = live.filter(claim => claim.status === "Unsupported" || claim.status === "Conflicting");
  const supported = live.filter(claim => claim.status === "Supported").length;
  const written = project.sections.filter(section => section.body.trim());
  const empty = project.sections.filter(section => !section.body.trim() && !/^(references|bibliography)$/i.test(section.title.trim()));
  const removed = project.verification?.removed ?? [];
  const revised = project.verification?.revised ?? [];
  const referenceSection = project.sections.find(section => /^(references|bibliography)$/i.test(section.title.trim()));
  const complete = !unchecked.length && !flagged.length && project.verification?.status !== "incomplete";
  const verifying = verifyRun?.status === "pending" || verifyRun?.status === "running";

  useEffect(() => {
    if (!accountReady) return;
    const controller = new AbortController();
    void Promise.all([orchestraCapabilities(controller.signal), orchestraRuns(project.id, controller.signal)]).then(([config, runs]) => {
      if (controller.signal.aborted) return;
      setCapabilities(config);
      setFigures(runs.filter(run => run.task === "figure" && run.decision === "accepted"));
    }).catch(() => undefined);
    return () => controller.abort();
  }, [accountReady, project.id]);

  useEffect(() => {
    if (!verifying || !verifyRun) return;
    let stopped = false;
    const timer = window.setInterval(async () => {
      try {
        const next = await orchestraRun(project.id, verifyRun.id);
        if (stopped || ["pending", "running"].includes(next.status)) return;
        const saved = await getStudioProject(project.id);
        adoptServerCopy(saved.project, saved.version);
        setVerifyRun(next);
        if (next.status !== "completed") setMessage(friendlyReasons[next.reason ?? ""] ?? "Final review could not finish. Try again.");
      } catch { /* keep polling */ }
    }, 1500);
    return () => { stopped = true; window.clearInterval(timer); };
  }, [adoptServerCopy, project.id, verifyRun, verifying]);

  async function act(label: string, work: () => Promise<void>) {
    if (busy) return;
    setBusy(label);
    setMessage("");
    try { await work(); } catch (failure) { setMessage(failure instanceof Error ? failure.message : "This action could not finish."); }
    finally { setBusy(""); }
  }

  async function exportAs(format: "docx" | "latex" | "bibtex" | "archive" | "pdf", allowUnverifiedDraft = false) {
    const version = await syncProject(project);
    let response: Response;
    try {
      response = await orchestraExport(project.id, { version, venue, format, disclosure, citation_style: style,
        figures: includeFigures ? figures.map(run => run.id).slice(0, 8) : [], allow_unverified_draft: allowUnverifiedDraft });
    } catch (failure) {
      if (failure instanceof UnverifiedReferencesError) {
        setBlocked({ format, references: failure.references });
        return;
      }
      throw failure;
    }
    setBlocked(undefined);
    const names = { docx: "manuscript.docx", latex: "manuscript.tex", bibtex: "references.bib", archive: "manuscript-source.zip", pdf: "manuscript.pdf" };
    download(await response.blob(), names[format]);
    if (Number(response.headers.get("X-CiteWise-Unverified-References") ?? 0) > 0) {
      setMessage("Exported as a draft: unverified references are marked in the bibliography and named in the draft notice.");
    } else if (response.headers.get("X-CiteWise-Verification") === "incomplete") {
      setMessage("Exported as a draft: some statements have not passed final evidence review, so the document is marked as a draft.");
    }
  }

  return <section className="studio-panel studio-stack studio-review">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow"><h2>Review &amp; export</h2>
        <p>{written.length} of {project.sections.length} sections written · {complete ? "Final evidence review complete" : "Final evidence review incomplete"}</p></div>
      <button className="studio-button secondary" type="button" onClick={onWrite}>Back to writing</button>
    </div>
    {message && <p role="status" className="studio-note">{message}</p>}

    <section className="studio-item studio-stack" aria-label="Evidence review">
      <h3>Evidence review</h3>
      <p>{supported} statements match their sources{partial.length ? ` · ${partial.length} partly supported` : ""}
        {unchecked.length ? ` · ${unchecked.length} not yet checked` : ""}{removed.length ? ` · ${removed.length} removed for lack of support` : ""}.</p>
      {(unchecked.length > 0 || flagged.length > 0) && <button type="button" className="studio-button" disabled={!accountReady || verifying || Boolean(busy)}
        onClick={() => void act("verify", async () => setVerifyRun(await startOrchestra(project.id, {
          version: await syncProject(project), task: "verify_manuscript", instructions: "", venue: "article" })))}>
        {verifying ? "Reviewing research accuracy…" : `Check ${unchecked.length + flagged.length} statements`}</button>}
      {partial.length > 0 && <details><summary>Partly supported statements ({partial.length})</summary>
        <ul>{partial.map(claim => <li key={claim.id}><p>{claim.text}</p>{claim.passage && <blockquote>{claim.passage}</blockquote>}</li>)}</ul>
      </details>}
      {flagged.length > 0 && <details open><summary>Statements that need your attention ({flagged.length})</summary>
        <ul>{flagged.map(claim => <li key={claim.id}><strong>{claim.status}</strong> · {claim.text}</li>)}</ul></details>}
      {revised.length > 0 && <details><summary>Corrected to match the source ({revised.length})</summary>
        <p>These generated statements did not match their cited passage. They were rewritten from that passage and checked again.</p>
        <ul>{revised.map(item => <li key={item.claimId}>{item.text}</li>)}</ul></details>}
      {removed.length > 0 && <details><summary>Removed during review ({removed.length})</summary>
        <p>These generated statements were not supported by their cited passage, even after one correction attempt from that passage, and were removed.</p>
        <ul>{removed.map((item, index) => <li key={index}>{item.text} <small>({item.status})</small></li>)}</ul></details>}
    </section>

    <section className="studio-item studio-stack" aria-label="Completeness">
      <h3>Completeness</h3>
      <ul className="studio-review-sections">{project.sections.map(section => {
        const status = sectionStatus(section);
        return <li key={section.id}><strong>{section.title || "Untitled section"}</strong>
          <span className={`studio-status studio-status-${status.tone}`}>{status.label}</span></li>;
      })}</ul>
      {empty.length > 0 && <p>Missing information: {empty.map(section => section.title).join(", ")}. Add your own content or find sources with full text.</p>}
    </section>

    <section className="studio-item studio-stack" aria-label="References">
      <h3>References</h3>
      {referenceSection?.body.trim() ? <pre className="studio-references">{referenceSection.body}</pre>
        : <p>References appear after the manuscript is generated and reviewed. Only sources used in the text are listed.</p>}
    </section>

    {blocked && <section className="studio-item studio-stack" role="alert" aria-label="References needing verification">
      <h3>References need verification before final export</h3>
      <p>CiteWise could not confirm the publication details of {blocked.references.length === 1 ? "this cited source" : "these cited sources"}.
        Re-check the identity, replace the source in Research, or export a clearly marked draft.</p>
      <ul>{blocked.references.map(reference => <li key={reference.sourceId}>{reference.title}
        <small> · {reference.status.replaceAll("_", " ")}</small>
        {reference.paperId && <button type="button" className="studio-button secondary" disabled={Boolean(recheck[reference.sourceId])}
          onClick={() => void retryPublicationVerification(reference.paperId!).then(() =>
            setRecheck(current => ({ ...current, [reference.sourceId]: "Re-check started. Try the export again in a minute." })))
            .catch((failure: unknown) => setRecheck(current => ({ ...current,
              [reference.sourceId]: failure instanceof Error ? failure.message : "Re-check is not available yet." })))}>
          Re-check publication identity</button>}
        {recheck[reference.sourceId] && <small> {recheck[reference.sourceId]}</small>}</li>)}</ul>
      <div className="studio-actions">
        <button type="button" className="studio-button secondary" onClick={() => void act("export", () => exportAs(blocked.format, true))}>
          Export as draft with these marked</button>
        <button type="button" className="studio-button secondary" onClick={onWrite}>Return to the manuscript</button>
      </div>
    </section>}
    <SuggestedVisuals project={project} update={update} accountReady={accountReady} onUseFigure={figure => setFigurePreset({ ...figure })} />
    <FigurePanel preset={figurePreset} project={project} accountReady={accountReady} modelAvailable={Boolean(capabilities?.model_transport)}
      syncProject={syncProject} onAccepted={run => setFigures(current => [run, ...current.filter(item => item.id !== run.id)])} />

    <details className="studio-item"><summary>Literature comparison table</summary><LiteratureMatrix project={project} update={update} /></details>

    <section className="studio-item studio-stack" aria-label="Export">
      <h3>Export</h3>
      {!complete && <p className="studio-note">Final evidence review is incomplete. Exports are labelled as drafts until every statement is checked.</p>}
      <div className="studio-pair">
        <label>Citations in the text<select value={style} onChange={event => setStyle(event.target.value as "numeric" | "none")}>
          <option value="numeric">Numbered citations [1]</option><option value="none">References list only</option></select></label>
        <label>Publication format<select value={venue} onChange={event => setVenue(event.target.value as OrchestraVenue)}>
          <option value="article">General article</option><option value="cvpr2025">CVPR 2025</option><option value="iclr2025">ICLR 2025</option></select></label>
      </div>
      <label>AI assistance disclosure<textarea rows={2} maxLength={560} value={disclosureBase} onChange={event => setDisclosure(event.target.value)} /></label>
      <label className="studio-check"><input type="checkbox" checked={authorReviewed} onChange={event => setAuthorReviewed(event.target.checked)} />
        I have reviewed and edited this manuscript (adds this statement to the disclosure)</label>
      {figures.length > 0 && <label className="studio-check"><input type="checkbox" checked={includeFigures}
        onChange={event => setIncludeFigures(event.target.checked)} /> Include {figures.length} accepted figure{figures.length > 1 ? "s" : ""}</label>}
      <div className="studio-actions">
        {([["docx", "Word (DOCX)"], ["latex", "LaTeX"], ["bibtex", "BibTeX"], ["archive", "Source archive"], ["pdf", "PDF"]] as const)
          .filter(([format]) => format !== "pdf" || capabilities?.pdf_export).map(([format, label]) =>
            <button key={format} type="button" className={format === "docx" ? "studio-button" : "studio-button secondary"}
              disabled={!accountReady || Boolean(busy) || !written.length} onClick={() => void act(format, () => exportAs(format))}>
              {busy === format ? "Preparing…" : label}</button>)}
        <button type="button" className="studio-button secondary" disabled={!written.length}
          onClick={() => download(new Blob([manuscriptMarkdown(project, disclosure)], { type: "text/markdown;charset=utf-8" }), "citewise-manuscript.md")}>Markdown</button>
      </div>
    </section>
  </section>;
}
