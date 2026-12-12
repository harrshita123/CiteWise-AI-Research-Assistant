import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { type Project } from "./model";
import { manuscriptReadiness, sectionConfidence } from "./sectionConfidence";
import LiteratureMatrix from "./LiteratureMatrix";
import FigurePanel from "./FigurePanel";
import PublicationFormatting from "./PublicationFormatting";
import SuggestedVisuals from "./SuggestedVisuals";
import { orchestraCapabilities, orchestraExport, orchestraRun, orchestraRuns, referenceStatus, type ReferenceStatus, startOrchestra,
  type OrchestraCapabilities, type OrchestraFigure, type OrchestraRun, type ExportVenue, UnverifiedReferencesError,
  type UnverifiedReference } from "./orchestraApi";
import { retryPublicationVerification } from "../services/papersApi";
import { friendlyReasons } from "./ManuscriptGenerator";
import { getStudioProject } from "./studioApi";
import { formatManuscript, formattedPdfUrl, latestFormatting, originalityReport, publicationTemplates } from "./originalityApi";
import { openScientificIssues } from "./scientificIssues";
import { headline, type FormattingArtifact, type OriginalityReport, type TemplateProfile } from "./originality";

type ExportFormat = "docx" | "latex" | "bibtex" | "archive" | "pdf" | "markdown";
const formats: [ExportFormat, string][] = [["docx", "Word (DOCX)"], ["latex", "LaTeX"], ["bibtex", "BibTeX"],
  ["archive", "Source archive"], ["pdf", "PDF"], ["markdown", "Markdown"]];

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; onWrite: (sectionId?: string) => void; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>; adoptServerCopy: (project: Project, version: number) => void;
  onOriginality: () => void; onRefine: () => void;
};

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function StudioReview({ project, update, onWrite, accountReady, syncProject, adoptServerCopy, onOriginality, onRefine }: Props) {
  const [capabilities, setCapabilities] = useState<OrchestraCapabilities>();
  const [figures, setFigures] = useState<OrchestraRun[]>([]);
  const [verifyRun, setVerifyRun] = useState<OrchestraRun>();
  const publication = project.publication ?? {};
  const updatePublication = (patch: Partial<NonNullable<Project["publication"]>>) => update({ publication: { ...publication, ...patch } });
  const [templates, setTemplates] = useState<TemplateProfile[]>([]);
  const [pdfPreview, setPdfPreview] = useState(false);
  const venue = (templates.find(row => row.id === publication.template)?.id ?? "article") as ExportVenue;
  const usesPreview = venue === "ieee_conference" || venue === "springer_lncs";
  const [originality, setOriginality] = useState<OriginalityReport>();
  const [preview, setPreview] = useState<{ key: string; artifact: FormattingArtifact }>();
  useEffect(() => {
    if (!accountReady) return;
    let stopped = false;
    void originalityReport(project.id).then(report => { if (!stopped) setOriginality(report); }).catch(() => {});
    void publicationTemplates().then(config => {
      if (!stopped) { setTemplates(config.templates); setPdfPreview(config.pdf_preview); }
    }).catch(() => { if (!stopped) setMessage("Publication templates could not be loaded. Reopen Review & Export to try again."); });
    return () => { stopped = true; };
  }, [accountReady, project.id]);
  const style = publication.citation_style ?? "numeric";
  const includeFigures = publication.include_figures !== false;
  const [figurePreset, setFigurePreset] = useState<OrchestraFigure>();
  const [blocked, setBlocked] = useState<{ format: ExportFormat | "preview" | "final"; references: UnverifiedReference[] }>();
  const [recheck, setRecheck] = useState<Record<string, string>>({});
  const disclosureBase = publication.ai_disclosure ?? "This manuscript was drafted with AI assistance in CiteWise from the cited open-access sources.";
  const authorReviewed = Boolean(project.authorReviewed);
  const disclosure = authorReviewed ? `${disclosureBase.trim()} The author reviewed and edited the content.` : disclosureBase;
  const [busy, setBusy] = useState("");
  const actionPending = useRef(false);
  const figureIds = includeFigures ? figures.map(run => run.id).slice(0, 8) : [];
  const previewKey = JSON.stringify([venue, publication, disclosure, figureIds, project.title, project.topic,
    project.sections, project.references, project.claims, project.candidates, project.approved, project.tables, project.verification, project.scientificReview]);
  const formatting = preview?.artifact.template === venue
    ? { ...preview.artifact, outdated: preview.artifact.outdated || preview.key !== previewKey } : null;
  const renderOptions = { disclosure, citation_style: style, figures: figureIds };
  // Reopening Review & Export, refreshing the page or switching templates shows the template's saved preview at once,
  // when the server confirms it still matches the current manuscript revision. No compile, no model call.
  const keyRef = useRef(previewKey);
  keyRef.current = previewKey;
  useEffect(() => {
    if (!["article", "ieee_conference", "springer_lncs"].includes(venue)) return;
    let active = true;
    latestFormatting(project.id, venue).then(({ artifact }) => {
      if (!active || !artifact?.has_pdf || artifact.outdated || artifact.template !== venue) return;
      setPreview(current => current?.artifact.template === venue ? current : { key: keyRef.current, artifact });
    }).catch(() => undefined);
    return () => { active = false; };
  }, [project.id, venue]);
  const [message, setMessage] = useState("");

  const bodies = new Map(project.sections.map(section => [section.id, section.body]));
  const live = project.claims.filter(claim => claim.text && bodies.get(claim.sectionId ?? "")?.includes(claim.text));
  const unchecked = live.filter(claim => claim.status === "Not checked" && claim.passageId);
  const scientificIssues = openScientificIssues(project);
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
    if (actionPending.current) return;
    actionPending.current = true;
    setBusy(label);
    setMessage("");
    try { await work(); } catch (failure) { setMessage(failure instanceof Error ? failure.message : "This action could not finish."); }
    finally { actionPending.current = false; setBusy(""); }
  }

  async function renderPreview(version: number, final: boolean, allowUnverifiedDraft = false) {
    const artifact = await formatManuscript(project.id, { ...renderOptions, version, template: venue, final,
      include_accepted_figures: false, allow_unverified_draft: allowUnverifiedDraft });
    setPreview({ key: previewKey, artifact });
    return artifact;
  }

  async function previewAs(final: boolean, allowUnverifiedDraft = false) {
    setBlocked(undefined);
    try {
      // A draft preview is always a marked draft: unverified references are flagged in the PDF instead of blocking it.
      // Final validation keeps every publication requirement.
      await renderPreview(await syncProject(project), final, allowUnverifiedDraft || !final);
    } catch (failure) {
      if (failure instanceof UnverifiedReferencesError) {
        // Final validation never passes with unverified publication details; say why, next to the references.
        setBlocked({ format: final ? "final" : "preview", references: failure.references });
        return;
      }
      throw failure;
    }
  }

  async function exportAs(format: ExportFormat, allowUnverifiedDraft = false) {
    const version = await syncProject(project);
    let response: Response;
    try {
      if (format === "pdf" && usesPreview) {
        const artifact = formatting?.has_pdf && !formatting.outdated && (!formatting.options?.allow_unverified || allowUnverifiedDraft)
          ? formatting : await renderPreview(version, false, allowUnverifiedDraft);
        if (!artifact.has_pdf) throw new Error(artifact.validation.label);
        const finalPdf = artifact.validation.status === "passed";
        response = await fetch(formattedPdfUrl(project.id, artifact.id, finalPdf), { credentials: "include" });
        if (!response.ok || response.headers.get("X-CiteWise-Outdated") === "1") {
          throw new Error("This PDF is no longer current. Update the preview before downloading.");
        }
        download(await response.blob(), finalPdf ? "manuscript.pdf" : "manuscript-draft.pdf");
        setBlocked(undefined);
        if (!finalPdf) setMessage("Downloaded the draft PDF. Complete final validation before submission.");
        return;
      }
      response = await orchestraExport(project.id, { ...renderOptions, version, venue, format, allow_unverified_draft: allowUnverifiedDraft });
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
  const tiles: { label: string; value: string; detail: string; tone: "ok" | "warn" | "neutral"; action?: () => void; actionLabel?: string }[] = [
    { label: "Completeness", value: `${readiness.sections.withText} of ${readiness.sections.total}`,
      detail: `sections have text · ${readiness.sections.generated} written from evidence, ${readiness.sections.deterministic} built from records`,
      tone: readiness.sections.empty.length ? "warn" : "ok" },
    { label: "Scientific evidence", value: evidence.coverage === null ? (evidence.unchecked ? "Pending" : "None") : `${evidence.coverage}%`,
      detail: evidence.assessed ? `${evidence.supported} of ${evidence.assessed} checked statements fully supported` : "No statements checked yet",
      tone: evidence.coverage !== null && evidence.coverage >= 85 && !evidence.unchecked ? "ok" : evidence.assessed ? "warn" : "neutral" },
    { label: "Citation verification", value: referenceState.total ? `${referenceState.verified} of ${referenceState.total}` : "None",
      detail: "Cited sources with verified publication details", tone: referenceState.unverified ? "warn" : "neutral" },
    { label: "Refinement", value: project.refinements?.some(entry => entry.status === "applied") ? "Revisions recorded" : "No revisions recorded",
      detail: project.authorReviewed ? "Author review confirmed" : "Author review pending", tone: "neutral", action: onRefine, actionLabel: "Open refinement" },
    { label: "Originality review", value: headline(originality).value,
      detail: originality?.outdated ? "The manuscript changed after the last check" : originality?.status_label ?? "Run the originality check",
      tone: originality?.status === "no_unresolved_issues" && !originality.outdated ? "ok" : "warn", action: onOriginality, actionLabel: "Open originality review" },
  ];
  const originalityReady = originality?.status === "no_unresolved_issues" && !originality.outdated;
  const draftReasons = [
    readiness.sections.empty.length ? "Missing section text" : "",
    evidence.unchecked || project.verification?.status === "incomplete" ? "Incomplete evidence review" : "",
    evidence.unresolved || scientificIssues.length ? "Unresolved scientific statements" : "",
    referenceState.unverified ? "Unverified publication details" : "",
    !originalityReady ? "Originality review pending or unresolved" : "",
  ].filter(Boolean);
  const exportNote = readiness.exportEligibility === "unavailable" ? "Nothing to export yet."
    : draftReasons.length ? `Draft export: ${draftReasons.join(" · ")}.`
    : usesPreview ? "Run final validation to download a submission PDF." : "Review the selected template and export your manuscript.";

  return <section className="studio-panel studio-stack studio-review">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow"><h2>Review &amp; export</h2><p>{exportNote}</p></div>
      <button className="studio-button secondary" type="button" onClick={() => onWrite()}>Back to writing</button>
    </div>
    {message && <p role="status" className="studio-note">{message}</p>}

    <section aria-label="Manuscript readiness" className="studio-readiness">
      {tiles.map(tile => <div key={tile.label} className={`studio-readiness-tile studio-readiness-${tile.tone}`}>
        <small>{tile.label}</small><strong>{tile.value}</strong><span>{tile.detail}</span>
        {tile.action && <button type="button" className="studio-link" onClick={tile.action}>{tile.actionLabel}</button>}</div>)}
    </section>

    <section className="studio-item studio-stack" aria-label="Issues requiring attention">
      <div className="studio-actions"><h3 className="studio-grow">Issues requiring attention</h3>
        {(unchecked.length > 0 || flagged.length > 0) && <button type="button" className="studio-button" disabled={!accountReady || verifying || Boolean(busy)}
          onClick={() => void act("verify", async () => setVerifyRun(await startOrchestra(project.id, {
            version: await syncProject(project), task: "verify_manuscript", instructions: "", venue: "article" })))}>
          {verifying ? "Reviewing research accuracy…" : `Check ${unchecked.length + flagged.length} statement${unchecked.length + flagged.length === 1 ? "" : "s"}`}</button>}
      </div>
      {!!scientificIssues.length && <p>{scientificIssues.length} scientific {scientificIssues.length === 1 ? "claim needs" : "claims need"} review.{" "}
        <button type="button" className="studio-link" onClick={onOriginality}>Open scientific review</button></p>}
      {!readiness.attention.length && !unverifiedReferences.length && !scientificIssues.length ? <p>No open issues. Read the manuscript once more before you export it.</p> :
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
        <div className="studio-evidence-scroll"><table className="studio-confidence-table"><thead><tr><th scope="col">Section</th><th scope="col">Evidence</th>
          <th scope="col">Supported</th><th scope="col">Partly</th><th scope="col">Unsupported</th><th scope="col">Not checked</th>
          <th scope="col">Removed</th><th scope="col">Sources</th></tr></thead>
          <tbody>{project.sections.map(section => {
            const row = sectionConfidence(project, section);
            return <tr key={section.id}><th scope="row">{section.title || "Untitled section"}</th><td>{row.label}</td>
              <td>{row.counts.supported}</td><td>{row.counts.partial}</td><td>{row.counts.unsupported + row.counts.contradicted}</td>
              <td>{row.counts.unchecked + row.counts.changed}</td><td>{row.counts.removed}</td><td>{row.sources.length}</td></tr>;
          })}</tbody></table></div>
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

    <PublicationFormatting project={project} updatePublication={updatePublication} templates={templates} template={venue}
      figures={figures} artifact={formatting} pdfPreview={pdfPreview} busy={busy} accountReady={accountReady && written.length > 0}
      onPreview={final => void act("format", () => previewAs(final))} />

    <details className="studio-item" aria-label="References">
      <summary>References and publication verification</summary>
      {referenceSection?.body.trim() ? <>
        <p><small>{referenceState.verified} of {referenceState.total} cited sources have verified publication details. Only sources used in the text are listed.</small></p>
        <pre className="studio-references">{referenceSection.body}</pre>
        <ul>{(project.references ?? []).map(reference => {
          const source = candidates.get(reference.sourceId);
          return source && (source.paperId || source.doi) ? <li key={reference.sourceId}>
            {source.paperId ? <Link to={`/papers?paper=${encodeURIComponent(source.paperId)}`}>{source.title}</Link> : source.title}
            {source.doi && <> · <a href={`https://doi.org/${encodeURI(source.doi)}`} target="_blank" rel="noreferrer">DOI</a></>}
          </li> : null;
        })}</ul></>
        : <p>References appear after the manuscript is generated and reviewed. Only sources used in the text are listed.</p>}
    </details>

    {blocked && <section className="studio-item studio-stack" role="alert" aria-label="References needing verification">
      <h3>{blocked.format === "final" ? "Final validation stopped: references need verification" : "References need verification before final export"}</h3>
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
        {blocked.format !== "final" && <button type="button" className="studio-button secondary" onClick={() => { const format = blocked.format;
          void act(format === "preview" ? "format" : "export",
          () => format === "preview" ? previewAs(false, true) : exportAs(format as ExportFormat, true)); }}>
          {blocked.format === "preview" ? "Preview draft with these marked" : "Export as draft with these marked"}</button>}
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

    <section className="studio-item studio-stack" aria-label="AI assistance disclosure">
      <h3>AI assistance disclosure</h3>
      <label>Disclosure<textarea rows={2} maxLength={545} value={disclosureBase} disabled={Boolean(busy)}
        onChange={event => updatePublication({ ai_disclosure: event.target.value })} /></label>
      <label className="studio-check"><input type="checkbox" checked={authorReviewed} disabled={Boolean(busy)}
        onChange={event => update({ authorReviewed: event.target.checked })} />
        I have reviewed and edited this manuscript</label>
    </section>

    <section className="studio-item studio-stack" aria-label="Export">
      <h3>Export</h3>
      <div className="studio-actions">
        {formats.filter(([format]) => templates.find(row => row.id === venue)?.formats.includes(format)
          && (format !== "pdf" || (usesPreview ? pdfPreview : capabilities?.pdf_export))).map(([format, label]) =>
            <button key={format} type="button" className="studio-button secondary"
              disabled={!accountReady || Boolean(busy) || !written.length} onClick={() => void act(format, () => exportAs(format))}>
              {busy === format ? "Preparing…" : format === "pdf" && usesPreview
                ? formatting?.validation.status === "passed" && !formatting.outdated ? "Final PDF" : "Draft PDF" : label}</button>)}
      </div>
    </section>
  </section>;
}
