import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { type Project } from "./model";
import { manuscriptReadiness, sectionConfidence } from "./sectionConfidence";
import LiteratureMatrix from "./LiteratureMatrix";
import FigurePanel from "./FigurePanel";
import SuggestedVisuals from "./SuggestedVisuals";
import { orchestraCapabilities, orchestraExport, orchestraRun, orchestraRuns, referenceStatus, type ReferenceStatus, startOrchestra,
  type OrchestraCapabilities, type OrchestraFigure, type OrchestraRun, type ExportVenue, UnverifiedReferencesError,
  type UnverifiedReference } from "./orchestraApi";
import { retryPublicationVerification } from "../services/papersApi";
import { friendlyReasons } from "./ManuscriptGenerator";
import { getStudioProject } from "./studioApi";
import { latestFormatting, originalityReport } from "./originalityApi";
import { headline, type FormattingArtifact, type OriginalityReport } from "./originality";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; onWrite: (sectionId?: string) => void; accountReady: boolean;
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
  const [venue, setVenue] = useState<ExportVenue>(project.publication?.template === "ieee_conference" || project.publication?.template === "springer_lncs"
    ? project.publication.template : "article");
  const [originality, setOriginality] = useState<OriginalityReport>();
  const [formatting, setFormatting] = useState<FormattingArtifact | null>(null);
  useEffect(() => {
    if (!accountReady) return;
    let stopped = false;
    void originalityReport(project.id).then(report => { if (!stopped) setOriginality(report); }).catch(() => {});
    void latestFormatting(project.id).then(result => { if (!stopped) setFormatting(result.artifact); }).catch(() => {});
    return () => { stopped = true; };
  }, [accountReady, project.id]);
  const [style, setStyle] = useState<"numeric" | "none">("numeric");
  const [includeFigures, setIncludeFigures] = useState(true);
  // The disclosure only states author review once the author has confirmed it.
  const [figurePreset, setFigurePreset] = useState<OrchestraFigure>();
  const [blocked, setBlocked] = useState<{ format: "docx" | "latex" | "bibtex" | "archive" | "pdf" | "markdown"; references: UnverifiedReference[] }>();
  const [recheck, setRecheck] = useState<Record<string, string>>({});
  const [disclosureBase, setDisclosure] = useState("This manuscript was drafted with AI assistance in CiteWise from the cited open-access sources.");
  const authorReviewed = Boolean(project.authorReviewed);
  const disclosure = authorReviewed ? `${disclosureBase.trim()} The author reviewed and edited the content.` : disclosureBase;
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");

  const bodies = new Map(project.sections.map(section => [section.id, section.body]));
  const live = project.claims.filter(claim => claim.text && bodies.get(claim.sectionId ?? "")?.includes(claim.text));
  const unchecked = live.filter(claim => claim.status === "Not checked" && claim.passageId);
  const partial = live.filter(claim => claim.status === "Partially supported");
  const flagged = live.filter(claim => claim.status === "Unsupported" || claim.status === "Conflicting");
  const written = project.sections.filter(section => section.body.trim());
  const removed = project.verification?.removed ?? [];
  const revised = project.verification?.revised ?? [];
  const referenceSection = project.sections.find(section => /^(references|bibliography)$/i.test(section.title.trim()));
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

  async function exportAs(format: "docx" | "latex" | "bibtex" | "archive" | "pdf" | "markdown", allowUnverifiedDraft = false) {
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
    const names = { docx: "manuscript.docx", latex: "manuscript.tex", bibtex: "references.bib", archive: "manuscript-source.zip", pdf: "manuscript.pdf",
      markdown: "manuscript.md" };
    download(await response.blob(), names[format]);
    if (Number(response.headers.get("X-CiteWise-Unverified-References") ?? 0) > 0) {
      setMessage("Exported as a draft: unverified references are marked in the bibliography and named in the draft notice.");
    } else if (response.headers.get("X-CiteWise-Verification") === "incomplete") {
      setMessage("Exported as a draft: some statements have not passed final evidence review, so the document is marked as a draft.");
    }
  }

  // The saved bibliography records publication status at writing time; the author may since have re-checked a paper
  // or chosen its edition in the Library. Review and export eligibility use the current status.
  const [liveReferences, setLiveReferences] = useState<Record<string, ReferenceStatus>>({});
  const referenceKey = (project.references ?? []).map(row => row.sourceId).join("|");
  useEffect(() => {
    if (!referenceKey || !accountReady) return;
    const controller = new AbortController();
    referenceStatus(project.id, controller.signal).then(result => setLiveReferences(result.references)).catch(() => undefined);
    return () => controller.abort();
  }, [project.id, referenceKey, accountReady]);
  const reviewed = useMemo(() => ({ ...project, references: project.references?.map(row =>
    liveReferences[row.sourceId] ? { ...row, verified: liveReferences[row.sourceId].verified } : row) }), [project, liveReferences]);
  const readiness = manuscriptReadiness(reviewed);
  const { verification: evidence, references: referenceState } = readiness;
  const candidates = new Map(project.candidates.map(source => [source.id, source]));
  const unverifiedReferences = (reviewed.references ?? []).filter(row => !row.verified);
  const editionChoice = (sourceId: string, paperId?: string | null) => {
    const live = liveReferences[sourceId];
    return paperId && (live?.reason_code === "ambiguous_editions" || live?.status === "conflicting")
      ? <Link className="studio-button secondary" to={`/papers?paper=${encodeURIComponent(paperId)}`}>Choose the edition you read</Link> : null;
  };
  const recheckReference = (sourceId: string, paperId: string) => void retryPublicationVerification(paperId).then(() =>
    setRecheck(current => ({ ...current, [sourceId]: "Re-check started. Try the export again in a minute." })))
    .catch((failure: unknown) => setRecheck(current => ({ ...current,
      [sourceId]: failure instanceof Error ? failure.message : "Re-check is not available yet." })));
  const tiles: { label: string; value: string; detail: string; tone: "ok" | "warn" | "neutral" }[] = [
    { label: "Completeness", value: `${readiness.sections.withText} of ${readiness.sections.total}`,
      detail: `sections have text · ${readiness.sections.generated} written from evidence, ${readiness.sections.deterministic} built from records`,
      tone: readiness.sections.empty.length ? "warn" : "ok" },
    { label: "Evidence coverage", value: evidence.coverage === null ? (evidence.unchecked ? "Pending" : "None") : `${evidence.coverage}%`,
      detail: evidence.assessed ? `${evidence.supported} of ${evidence.assessed} checked statements fully supported` : "No statements checked yet",
      tone: evidence.coverage !== null && evidence.coverage >= 85 && !evidence.unchecked ? "ok" : evidence.assessed ? "warn" : "neutral" },
    { label: "Needs attention", value: String(readiness.attention.length), detail: readiness.attention.length === 1 ? "section" : "sections",
      tone: readiness.attention.length ? "warn" : "ok" },
    { label: "Publication details", value: referenceState.total ? `${referenceState.verified} of ${referenceState.total}` : "None",
      detail: referenceState.total ? "cited sources verified" : "References appear after generation", tone: referenceState.unverified ? "warn" : referenceState.total ? "ok" : "neutral" },
    { label: "Unsupported or removed", value: `${evidence.unresolved} · ${evidence.removed}`,
      detail: `${evidence.unresolved} unresolved in the text · ${evidence.removed} removed during review`, tone: evidence.unresolved ? "warn" : "neutral" },
    { label: "Textual similarity", value: headline(originality).value,
      detail: originality?.outdated ? "Outdated: check originality again" : headline(originality).detail || "Matched words over eligible words",
      tone: !originality || originality.status === "not_checked" || originality.outdated ? "neutral"
        : originality.status === "no_unresolved_issues" ? "ok" : "warn" },
    { label: "Originality issues", value: originality?.summary ? String(originality.summary.open_issues) : "Not checked",
      detail: originality?.status_label ?? "Run the originality check", tone: !originality?.summary ? "neutral" : originality.summary.open_issues ? "warn" : "ok" },
    { label: "Formatting", value: formatting ? (formatting.template === "ieee_conference" ? "IEEE" : formatting.template === "springer_lncs" ? "LNCS" : formatting.template) : "Not formatted",
      detail: formatting ? `${formatting.outdated ? "Outdated · " : ""}${formatting.validation.label}` : "Choose a template in Format",
      tone: !formatting || formatting.outdated ? "neutral" : formatting.validation.status === "passed" ? "ok" : "warn" },
    { label: "Human review", value: project.authorReviewed ? "Confirmed" : "Pending", detail: project.authorReviewed ? "You confirmed reviewing the manuscript" : "Confirm below before submitting",
      tone: project.authorReviewed ? "ok" : "neutral" },
  ];
  const exportNote = readiness.exportEligibility === "final" ? "Ready for final export."
    : readiness.exportEligibility === "unavailable" ? "Nothing to export yet."
    : `Draft export only: ${[
      readiness.sections.empty.length ? `${readiness.sections.empty.length} section${readiness.sections.empty.length === 1 ? "" : "s"} without text` : "",
      evidence.unchecked ? `${evidence.unchecked} statement${evidence.unchecked === 1 ? "" : "s"} not yet checked` : "",
      evidence.unresolved ? `${evidence.unresolved} unsupported statement${evidence.unresolved === 1 ? "" : "s"}` : "",
      referenceState.unverified ? `${referenceState.unverified} reference${referenceState.unverified === 1 ? "" : "s"} with unverified publication details` : "",
      !evidence.unchecked && project.verification?.status === "incomplete" ? "final evidence review did not finish" : "",
    ].filter(Boolean).join(", ")}.`;

  return <section className="studio-panel studio-stack studio-review">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow"><h2>Review &amp; export</h2><p>{exportNote}</p></div>
      <button className="studio-button secondary" type="button" onClick={() => onWrite()}>Back to writing</button>
    </div>
    {message && <p role="status" className="studio-note">{message}</p>}

    <section aria-label="Manuscript readiness" className="studio-readiness">
      {tiles.map(tile => <div key={tile.label} className={`studio-readiness-tile studio-readiness-${tile.tone}`}>
        <small>{tile.label}</small><strong>{tile.value}</strong><span>{tile.detail}</span></div>)}
    </section>

    <section className="studio-item studio-stack" aria-label="Issues requiring attention">
      <div className="studio-actions"><h3 className="studio-grow">Issues requiring attention</h3>
        {(unchecked.length > 0 || flagged.length > 0) && <button type="button" className="studio-button" disabled={!accountReady || verifying || Boolean(busy)}
          onClick={() => void act("verify", async () => setVerifyRun(await startOrchestra(project.id, {
            version: await syncProject(project), task: "verify_manuscript", instructions: "", venue: "article" })))}>
          {verifying ? "Reviewing research accuracy…" : `Check ${unchecked.length + flagged.length} statement${unchecked.length + flagged.length === 1 ? "" : "s"}`}</button>}
      </div>
      {!readiness.attention.length && !unverifiedReferences.length ? <p>No open issues. Read the manuscript once more before you export it.</p> :
        <ul className="studio-issues">{readiness.attention.map(row => <li key={row.sectionId}>
          <div className="studio-grow"><strong>{row.title}</strong><small>{row.reasons.join(" · ")}</small></div>
          <button type="button" className="studio-button secondary" onClick={() => onWrite(row.sectionId)}>Go to section</button>
        </li>)}
        {unverifiedReferences.map(row => {
          const source = candidates.get(row.sourceId);
          return <li key={row.sourceId}><div className="studio-grow"><strong>{source?.title ?? "Cited source"}</strong>
            <small>Publication details could not be confirmed yet{recheck[row.sourceId] ? ` · ${recheck[row.sourceId]}` : ""}</small></div>
            {editionChoice(row.sourceId, source?.paperId) ?? (source?.paperId && <button type="button" className="studio-button secondary" disabled={Boolean(recheck[row.sourceId])}
              onClick={() => recheckReference(row.sourceId, source.paperId!)}>Verify reference</button>)}</li>;
        })}</ul>}
      <details className="studio-advanced"><summary>Section-by-section evidence</summary>
        <table className="studio-confidence-table"><thead><tr><th scope="col">Section</th><th scope="col">Evidence</th>
          <th scope="col">Supported</th><th scope="col">Partly</th><th scope="col">Unsupported</th><th scope="col">Not checked</th>
          <th scope="col">Removed</th><th scope="col">Sources</th></tr></thead>
          <tbody>{project.sections.map(section => {
            const row = sectionConfidence(project, section);
            return <tr key={section.id}><th scope="row">{section.title || "Untitled section"}</th><td>{row.label}</td>
              <td>{row.counts.supported}</td><td>{row.counts.partial}</td><td>{row.counts.unsupported + row.counts.contradicted}</td>
              <td>{row.counts.unchecked + row.counts.changed}</td><td>{row.counts.removed}</td><td>{row.sources.length}</td></tr>;
          })}</tbody></table>
        {evidence.generationSupportRate !== null && <p><small>Across the manuscript, {evidence.supported} of the statements the writer drafted remain
          fully supported ({evidence.generationSupportRate}% of drafted statements, including those removed or dropped by writing checks).</small></p>}
        <p><small>Evidence coverage counts fully supported statements among checked factual statements. It is not a statistical
          confidence measure and does not prove a statement correct.</small></p>
      </details>
      <details className="studio-advanced"><summary>Technical evidence details</summary>
        {partial.length > 0 && <details><summary>Partly supported statements ({partial.length})</summary>
          <ul>{partial.map(claim => <li key={claim.id}><p>{claim.text}</p>{claim.passage && <blockquote>{claim.passage}</blockquote>}</li>)}</ul>
        </details>}
        {flagged.length > 0 && <details><summary>Statements not supported by their source ({flagged.length})</summary>
          <ul>{flagged.map(claim => <li key={claim.id}><strong>{claim.status}</strong> · {claim.text}</li>)}</ul></details>}
        {revised.length > 0 && <details><summary>Corrected to match the source ({revised.length})</summary>
          <p>These generated statements did not match their cited passage. They were rewritten from that passage and checked again.</p>
          <ul>{revised.map(item => <li key={item.claimId}>{item.text}</li>)}</ul></details>}
        {removed.length > 0 && <details><summary>Removed during review ({removed.length})</summary>
          <p>These generated statements were not supported by their cited passage, even after one correction attempt from that passage, and were removed.</p>
          <ul>{removed.map((item, index) => <li key={index}>{item.text} <small>({item.status})</small></li>)}</ul></details>}
        {!partial.length && !flagged.length && !revised.length && !removed.length && <p>No additional details.</p>}
      </details>
    </section>

    <section className="studio-item studio-stack" aria-label="References">
      <h3>References and publication verification</h3>
      {referenceSection?.body.trim() ? <>
        <p><small>{referenceState.verified} of {referenceState.total} cited sources have verified publication details. Only sources used in the text are listed.</small></p>
        <pre className="studio-references">{referenceSection.body}</pre></>
        : <p>References appear after the manuscript is generated and reviewed. Only sources used in the text are listed.</p>}
    </section>

    {blocked && <section className="studio-item studio-stack" role="alert" aria-label="References needing verification">
      <h3>References need verification before final export</h3>
      <p>CiteWise could not confirm the publication details of {blocked.references.length === 1 ? "this cited source" : "these cited sources"}.
        Re-check the identity, replace the source in Research, or export a clearly marked draft.</p>
      <ul>{blocked.references.map(reference => <li key={reference.sourceId}>{reference.title}
        <small> · {reference.status.replaceAll("_", " ")}</small>
        {reference.status === "conflicting" && reference.paperId
          ? <Link className="studio-button secondary" to={`/papers?paper=${encodeURIComponent(reference.paperId)}`}>Choose the edition you read</Link>
          : reference.paperId && <button type="button" className="studio-button secondary" disabled={Boolean(recheck[reference.sourceId])}
          onClick={() => recheckReference(reference.sourceId, reference.paperId!)}>Re-check publication identity</button>}
        {recheck[reference.sourceId] && <small> {recheck[reference.sourceId]}</small>}</li>)}</ul>
      <div className="studio-actions">
        <button type="button" className="studio-button secondary" onClick={() => void act("export", () => exportAs(blocked.format, true))}>
          Export as draft with these marked</button>
        <button type="button" className="studio-button secondary" onClick={() => onWrite()}>Return to the manuscript</button>
      </div>
    </section>}

    <details className="studio-item"><summary>Suggested figures and tables</summary>
      <div className="studio-stack">
        <SuggestedVisuals project={project} update={update} accountReady={accountReady} onUseFigure={figure => setFigurePreset({ ...figure })} />
        <FigurePanel preset={figurePreset} project={project} accountReady={accountReady} modelAvailable={Boolean(capabilities?.model_transport)}
          syncProject={syncProject} onAccepted={run => setFigures(current => [run, ...current.filter(item => item.id !== run.id)])} />
        <details><summary>Literature comparison table</summary><LiteratureMatrix project={project} update={update} /></details>
      </div>
    </details>

    <section className="studio-item studio-stack" aria-label="Export">
      <h3>Export</h3>
      {readiness.exportEligibility === "draft" && <p className="studio-note">{exportNote} Exports are labelled as drafts until these are resolved.</p>}
      <div className="studio-pair">
        <label>Citations in the text<select value={style} onChange={event => setStyle(event.target.value as "numeric" | "none")}>
          <option value="numeric">Numbered citations [1]</option><option value="none">References list only</option></select></label>
        <label>Publication format<select value={venue} onChange={event => setVenue(event.target.value as ExportVenue)}>
          <option value="article">General article</option><option value="ieee_conference">IEEE Conference</option>
          <option value="springer_lncs">Springer LNCS</option><option value="cvpr2025">CVPR 2025</option><option value="iclr2025">ICLR 2025</option></select></label>
      </div>
      <label>AI assistance disclosure<textarea rows={2} maxLength={560} value={disclosureBase} onChange={event => setDisclosure(event.target.value)} /></label>
      <label className="studio-check"><input type="checkbox" checked={authorReviewed} onChange={event => update({ authorReviewed: event.target.checked })} />
        I have reviewed and edited this manuscript (adds this statement to the disclosure)</label>
      {figures.length > 0 && <label className="studio-check"><input type="checkbox" checked={includeFigures}
        onChange={event => setIncludeFigures(event.target.checked)} /> Include {figures.length} accepted figure{figures.length > 1 ? "s" : ""}</label>}
      <div className="studio-actions">
        {([["docx", "Word (DOCX)"], ["latex", "LaTeX"], ["bibtex", "BibTeX"], ["archive", "Source archive"], ["pdf", "PDF"], ["markdown", "Markdown"]] as const)
          .filter(([format]) => (format !== "pdf" || capabilities?.pdf_export) && !(format === "docx" && (venue === "ieee_conference" || venue === "springer_lncs"))).map(([format, label]) =>
            <button key={format} type="button" className={format === "docx" ? "studio-button" : "studio-button secondary"}
              disabled={!accountReady || Boolean(busy) || !written.length} onClick={() => void act(format, () => exportAs(format))}>
              {busy === format ? "Preparing…" : label}</button>)}
      </div>
    </section>
  </section>;
}
