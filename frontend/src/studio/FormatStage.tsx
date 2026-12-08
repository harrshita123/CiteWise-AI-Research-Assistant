import { useCallback, useEffect, useRef, useState } from "react";
import type { Project } from "./model";
import { orchestraExport, orchestraRuns, UnverifiedReferencesError, type OrchestraRun } from "./orchestraApi";
import { formatManuscript, formattedPdfUrl, latestFormatting, publicationTemplates } from "./originalityApi";
import { authorProblems, emptyAuthor, type Author, type FormattingArtifact, type TemplateProfile } from "./originality";

type Props = { project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean;
  syncProject: (project: Project) => Promise<number>; onReview: () => void };

const PREVIEWABLE = ["ieee_conference", "springer_lncs"];

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function FormatStage({ project, update, accountReady, syncProject, onReview }: Props) {
  const [templates, setTemplates] = useState<TemplateProfile[]>([]);
  const [pdfPreview, setPdfPreview] = useState(false);
  const [figures, setFigures] = useState<OrchestraRun[]>([]);
  const [template, setTemplate] = useState(project.publication?.template && PREVIEWABLE.includes(project.publication.template)
    ? project.publication.template : "ieee_conference");
  const [artifact, setArtifact] = useState<FormattingArtifact | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [final, setFinal] = useState(false);
  const editVersion = useRef(0);
  const latest = useRef(project);
  latest.current = project;
  const { id } = project;
  const publication = project.publication ?? {};
  const authors: Author[] = publication.authors?.length ? publication.authors : [];
  const profile = templates.find(row => row.id === template);
  const wide = publication.full_width_figures ?? [];

  const setPublication = (patch: Partial<NonNullable<Project["publication"]>>) => {
    update({ publication: { ...publication, ...patch } });
    if (Object.keys(patch).some(key => key !== "template")) {
      editVersion.current++;
      setArtifact(current => current ? { ...current, outdated: true } : null);
    }
  };
  const setAuthor = (index: number, patch: Partial<Author>) =>
    setPublication({ authors: authors.map((row, position) => position === index ? { ...row, ...patch } : row) });

  const render = useCallback(async (chosen: string, asFinal: boolean) => {
    setBusy("format");
    setError("");
    try {
      const renderedVersion = editVersion.current;
      const version = await syncProject(latest.current);
      const result = await formatManuscript(id, { version, template: chosen, final: asFinal, allow_unverified_draft: !asFinal });
      setArtifact(renderedVersion === editVersion.current ? result : { ...result, outdated: true });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The manuscript could not be formatted.");
    } finally { setBusy(""); }
  }, [id, syncProject]);

  useEffect(() => {
    if (!accountReady) return;
    void publicationTemplates().then(result => { setTemplates(result.templates); setPdfPreview(result.pdf_preview); })
      .catch(failure => setError(failure instanceof Error ? failure.message : "Templates are unavailable."));
  }, [accountReady]);

  useEffect(() => {
    if (!accountReady) return;
    const controller = new AbortController();
    void orchestraRuns(id, controller.signal).then(runs => {
      if (!controller.signal.aborted) setFigures(runs.filter(run => run.task === "figure" && run.decision === "accepted"));
    }).catch(() => {
      if (!controller.signal.aborted) setFigures([]);
    });
    return () => controller.abort();
  }, [accountReady, id]);

  // Switching templates shows that template's stored document; a missing or outdated one is formatted again
  // (deterministic typesetting only, never a model call).
  useEffect(() => {
    if (!accountReady) return;
    let stopped = false;
    void latestFormatting(id, template).then(result => {
      if (stopped) return;
      setArtifact(result.artifact);
      if (!result.artifact || result.artifact.outdated) void render(template, false);
    }).catch(failure => { if (!stopped) setError(failure instanceof Error ? failure.message : "Formatting is unavailable."); });
    return () => { stopped = true; };
  }, [accountReady, id, template, render]);

  function choose(next: string) {
    setTemplate(next);
    setFinal(false);
    if (publication.template !== next) setPublication({ template: next });
  }

  async function source(kind: "archive" | "latex" | "bibtex") {
    setBusy(kind);
    setError("");
    try {
      const version = await syncProject(latest.current);
      const response = await orchestraExport(id, { version, venue: template as never, format: kind, figures: [], disclosure: "",
        allow_unverified_draft: !final });
      download(await response.blob(), kind === "archive" ? `manuscript-${template}-source.zip` : kind === "latex" ? "manuscript.tex" : "references.bib");
    } catch (failure) {
      setError(failure instanceof UnverifiedReferencesError ? `Verify these references first: ${failure.references.map(row => row.title).join("; ")}`
        : failure instanceof Error ? failure.message : "Export failed.");
    } finally { setBusy(""); }
  }

  const issues = artifact?.validation.issues ?? [];
  const blocking = issues.filter(row => row.severity === "blocking");
  const advisory = issues.filter(row => row.severity === "advisory");
  const previewUrl = artifact?.has_pdf ? formattedPdfUrl(id, artifact.id) : "";

  return <section className="studio-panel studio-format" aria-labelledby="format-title">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow"><h2 id="format-title">Format</h2>
        <p className="studio-muted">Typesets the same verified manuscript with the publisher's LaTeX template. No text is rewritten and no AI model is used.</p></div>
      <button type="button" className="studio-button secondary" onClick={onReview}>Continue to Review &amp; Export</button>
    </div>
    {error && <p role="alert" className="studio-note">{error}</p>}
    <div className="studio-format-layout">
      <div className="studio-format-controls">
        <fieldset className="studio-format-templates"><legend>Template</legend>
          {templates.filter(row => PREVIEWABLE.includes(row.id)).map(row => <label key={row.id} className={template === row.id ? "is-selected" : ""}>
            <input type="radio" name="template" value={row.id} checked={template === row.id} disabled={Boolean(busy)} onChange={() => choose(row.id)} />
            <span><strong>{row.name}</strong><small>{row.columns === 2 ? "Two-column" : "Single-column"} · {row.version}</small></span>
          </label>)}
          <small className="studio-muted">General Article, CVPR and ICLR remain available in Review &amp; Export.</small>
        </fieldset>
        {template === "ieee_conference" && figures.length > 0 && <fieldset className="studio-format-templates">
          <legend>Accepted figure width</legend>
          {figures.map((figure, index) => <label key={figure.id}>
            Figure {index + 1}
            <select aria-label={`Figure ${index + 1} width`} value={wide.includes(figure.id) ? "full" : "column"}
              disabled={Boolean(busy)} onChange={event => {
                const next = wide.filter(id => id !== figure.id);
                if (event.target.value === "full") next.push(figure.id);
                setPublication({ full_width_figures: next });
              }}>
              <option value="column">Single column</option>
              <option value="full">Full page width</option>
            </select>
          </label>)}
        </fieldset>}
        {profile && <details className="studio-advanced"><summary>About this template</summary>
          <dl className="studio-format-facts">
            <div><dt>Publisher</dt><dd>{profile.publisher}</dd></div><div><dt>Type</dt><dd>{profile.publication_type}</dd></div>
            <div><dt>Class</dt><dd><code>{profile.document_class}</code></dd></div><div><dt>Citations</dt><dd>{profile.citation_style}</dd></div>
            <div><dt>Figures</dt><dd>{profile.figure_rules}</dd></div><div><dt>Tables</dt><dd>{profile.table_rules}</dd></div>
          </dl>
          {profile.source_url && <p><a href={profile.source_url} target="_blank" rel="noreferrer">Official template source</a></p>}
          <p className="studio-muted">Following a template does not mean a paper is accepted or certified by the publisher. Check the venue's call for papers.</p>
        </details>}

        <fieldset className="studio-format-authors"><legend>Authors</legend>
          {authors.length === 0 && <p className="studio-muted">Add each author as they should appear. CiteWise never fills in author details.</p>}
          {authors.map((author, index) => <div key={index} className="studio-format-author">
            <div className="studio-format-author-head"><strong>Author {index + 1}</strong>
              <button type="button" className="studio-link" onClick={() => setPublication({ authors: authors.filter((_, position) => position !== index) })}>Remove</button></div>
            <label>Name<input value={author.name} maxLength={200} onChange={event => setAuthor(index, { name: event.target.value })} /></label>
            <div className="studio-pair">
              <label>Department<input value={author.department} maxLength={200} onChange={event => setAuthor(index, { department: event.target.value })} /></label>
              <label>Organization<input value={author.organization} maxLength={200} onChange={event => setAuthor(index, { organization: event.target.value })} /></label>
              <label>City<input value={author.city} maxLength={120} onChange={event => setAuthor(index, { city: event.target.value })} /></label>
              <label>Country<input value={author.country} maxLength={120} onChange={event => setAuthor(index, { country: event.target.value })} /></label>
              <label>Email<input type="email" value={author.email} maxLength={200} onChange={event => setAuthor(index, { email: event.target.value })} /></label>
              <label>ORCID<input value={author.orcid} maxLength={19} placeholder="0000-0000-0000-0000" onChange={event => setAuthor(index, { orcid: event.target.value.trim() })} /></label>
            </div>
            <label className="studio-check"><input type="checkbox" checked={author.corresponding} onChange={event => setAuthor(index, { corresponding: event.target.checked })} />Corresponding author</label>
            {authorProblems(author).map(problem => <small key={problem} role="alert" className="studio-status-warning">{problem}</small>)}
          </div>)}
          <button type="button" className="studio-button secondary" disabled={authors.length >= 20} onClick={() => setPublication({ authors: [...authors, emptyAuthor()] })}>Add author</button>
        </fieldset>
        <details className="studio-advanced" open={template === "springer_lncs"}><summary>Statements and limits</summary>
          {template === "springer_lncs" && <label>Running title<input value={publication.running_title ?? ""} maxLength={80}
            placeholder="Shortened title for page headers" onChange={event => setPublication({ running_title: event.target.value })} /></label>}
          <label>Disclosure of interests{template === "springer_lncs" ? " (required by LNCS)" : ""}<textarea rows={2} maxLength={1500}
            value={publication.disclosure_of_interests ?? ""} onChange={event => setPublication({ disclosure_of_interests: event.target.value })} /></label>
          <label>Acknowledgements<textarea rows={2} maxLength={3000} value={publication.acknowledgements ?? ""}
            onChange={event => setPublication({ acknowledgements: event.target.value })} /></label>
          <label>Page limit<input type="number" min={1} max={100} value={publication.page_limit ?? ""}
            onChange={event => setPublication({ page_limit: event.target.value ? Math.max(1, Math.min(100, Number(event.target.value))) : undefined })} /></label>
        </details>
        <div className="studio-actions">
          <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)} onClick={() => void render(template, final)}>
            {busy === "format" ? "Formatting…" : artifact?.outdated ? "Update preview" : "Format again"}</button>
          <label className="studio-check"><input type="checkbox" checked={final} onChange={event => { setFinal(event.target.checked); void render(template, event.target.checked); }} />Final validation</label>
        </div>
      </div>

      <div className="studio-format-preview">
        <div className="studio-format-status" role="status" aria-live="polite">
          {busy === "format" ? <><span className="studio-spinner" aria-hidden="true" /><strong>Applying {profile?.name ?? "template"} and compiling</strong></> : artifact ? <>
            <strong className={`studio-format-badge is-${artifact.validation.status}`}>{artifact.validation.label}</strong>
            <small>{[artifact.measurements.page_count ? `${artifact.measurements.page_count} page${artifact.measurements.page_count === 1 ? "" : "s"}` : "",
              artifact.measurements.columns_detected ? `${artifact.measurements.columns_detected}-column body measured` : "",
              `revision ${artifact.revision.version}`, artifact.options?.final ? "final check" : "draft check"].filter(Boolean).join(" · ")}</small>
            {artifact.outdated && <small className="studio-status-warning">Outdated: the manuscript changed after this preview.</small>}
            {final && !artifact.options?.final && !busy && <small className="studio-status-warning">This is the earlier draft preview; final validation has not run on it.</small>}
          </> : <small>{pdfPreview ? "No formatted document yet." : "The PDF preview needs the LaTeX sandbox, which is not configured here. LaTeX source export still works."}</small>}
        </div>
        {previewUrl ? <iframe key={artifact!.id} className="studio-format-frame" title={`${profile?.name ?? "Formatted"} preview`} src={previewUrl} />
          : <div className="studio-format-empty">{busy === "format" ? "Compiling…" : "The formatted PDF appears here."}</div>}
        <div className="studio-actions studio-format-downloads">
          {previewUrl && <a className="studio-button secondary" href={previewUrl} target="_blank" rel="noreferrer">Full screen</a>}
          {artifact && previewUrl && !artifact.outdated && artifact.validation.status === "passed"
            ? <a className="studio-button" href={formattedPdfUrl(id, artifact.id, true)}>Download final PDF</a>
            : previewUrl && <small>Complete final validation to download the submission PDF.</small>}
          <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void source("archive")}>LaTeX source (ZIP)</button>
          <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void source("bibtex")}>BibTeX</button>
        </div>
        {(blocking.length > 0 || advisory.length > 0) && <div className="studio-format-issues">
          {blocking.length > 0 && <><h3>Must fix ({blocking.length})</h3><ul>{blocking.map(row => <li key={row.code + row.message}>{row.message}</li>)}</ul></>}
          {advisory.length > 0 && <details><summary>Advisories ({advisory.length})</summary><ul>{advisory.map(row => <li key={row.code + row.message}>{row.message}</li>)}</ul></details>}
        </div>}
      </div>
    </div>
  </section>;
}
