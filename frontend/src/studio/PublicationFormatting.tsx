import { useEffect, useState } from "react";
import type { Project } from "./model";
import type { ExportVenue, OrchestraRun } from "./orchestraApi";
import { formattedPdfUrl } from "./originalityApi";
import { authorProblems, emptyAuthor, type Author, type FormattingArtifact, type TemplateProfile } from "./originality";

type Publication = NonNullable<Project["publication"]>;
type Props = { project: Project; updatePublication: (patch: Partial<Publication>) => void;
  templates: TemplateProfile[]; template: ExportVenue; figures: OrchestraRun[]; artifact: FormattingArtifact | null;
  pdfPreview: boolean; busy: string; accountReady: boolean; onPreview: (final: boolean) => void };

export default function PublicationFormatting({ project, updatePublication: setPublication, templates, template, figures,
  artifact, pdfPreview, busy, accountReady, onPreview }: Props) {
  const { id } = project;
  const publication = project.publication ?? {};
  const authors = publication.authors ?? [];
  const profile = templates.find(row => row.id === template);
  const wide = publication.full_width_figures ?? [];
  const previewSupported = template === "article" || template === "ieee_conference" || template === "springer_lncs";
  const previewUrl = artifact?.has_pdf && !artifact.outdated ? formattedPdfUrl(id, artifact.id) : "";
  // The panel loads the PDF itself and shows it from a local object URL: a frame pointed at the server URL while the
  // page is still loading can stay blank in Chrome's PDF viewer (seen after a refresh).
  const [frame, setFrame] = useState<{ url: string; source: string; error?: string }>();
  useEffect(() => {
    if (!previewUrl) { setFrame(undefined); return; }
    let objectUrl = "";
    let active = true;
    setFrame({ url: "", source: previewUrl });
    fetch(previewUrl, { credentials: "include" }).then(async response => {
      if (!response.ok) throw new Error(`The formatted PDF could not be loaded (HTTP ${response.status}).`);
      const blob = await response.blob();
      if (!active) return;
      objectUrl = URL.createObjectURL(blob.type === "application/pdf" ? blob : new Blob([blob], { type: "application/pdf" }));
      setFrame({ url: objectUrl, source: previewUrl });
    }).catch(failure => {
      if (active) setFrame({ url: "", source: previewUrl, error: failure instanceof Error ? failure.message : "The formatted PDF could not be loaded." });
    });
    return () => { active = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [previewUrl]);
  const issues = artifact?.validation.issues ?? [];
  const blocking = issues.filter(row => row.severity === "blocking");
  const advisory = issues.filter(row => row.severity === "advisory");
  const setAuthor = (index: number, patch: Partial<Author>) =>
    setPublication({ authors: authors.map((row, position) => position === index ? { ...row, ...patch } : row) });

  return <section className="studio-item studio-format" id="publication-formatting" aria-labelledby="publication-format-heading">
    <h3 id="publication-format-heading">Publication formatting</h3>
    <div className={"studio-format-layout" + (previewSupported ? "" : " studio-format-export-only")}>
      <div className="studio-format-controls">
        <label>Publication template<select aria-label="Publication template" value={template} disabled={!templates.length || Boolean(busy)}
          onChange={event => setPublication({ template: event.target.value })}>
          {!templates.length && <option value={template}>Templates unavailable</option>}
          {templates.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>
        <label>Citations in the text<select aria-label="Citations in the text" value={publication.citation_style ?? "numeric"} disabled={Boolean(busy)}
          onChange={event => setPublication({ citation_style: event.target.value === "none" ? "none" : "numeric" })}>
          <option value="numeric">Numbered citations [1]</option><option value="none">References list only</option>
        </select></label>
        {figures.length > 0 && <label className="studio-check"><input type="checkbox" disabled={Boolean(busy)}
          checked={publication.include_figures !== false} onChange={event => setPublication({ include_figures: event.target.checked })} />
          Include {figures.length} accepted figure{figures.length === 1 ? "" : "s"}</label>}
        {template === "ieee_conference" && publication.include_figures !== false && figures.length > 0 && <fieldset className="studio-format-templates">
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

        {previewSupported && <><details className="studio-advanced"><summary>Authors and affiliations</summary>
        <fieldset className="studio-format-authors" aria-label="Authors and affiliations">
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
        </fieldset></details>
        <details className="studio-advanced"><summary>Statements and limits</summary>
          {template === "springer_lncs" && <label>Running title<input value={publication.running_title ?? ""} maxLength={80}
            placeholder="Shortened title for page headers" onChange={event => setPublication({ running_title: event.target.value })} /></label>}
          <label>Disclosure of interests{template === "springer_lncs" ? " (required by LNCS)" : ""}<textarea rows={2} maxLength={1500}
            value={publication.disclosure_of_interests ?? ""} onChange={event => setPublication({ disclosure_of_interests: event.target.value })} /></label>
          <label>Acknowledgements<textarea rows={2} maxLength={3000} value={publication.acknowledgements ?? ""}
            onChange={event => setPublication({ acknowledgements: event.target.value })} /></label>
          <label>Page limit<input type="number" min={1} max={100} value={publication.page_limit ?? ""}
            onChange={event => setPublication({ page_limit: event.target.value ? Math.max(1, Math.min(100, Number(event.target.value))) : undefined })} /></label>
        </details></>}
        {previewSupported ? <div className="studio-actions">
          <button type="button" className="studio-button" disabled={!accountReady || !pdfPreview || Boolean(busy)}
            onClick={() => onPreview(false)}>{artifact?.outdated ? "Update draft preview" : "Preview draft"}</button>
          <button type="button" className="studio-button secondary" disabled={!accountReady || !pdfPreview || Boolean(busy)}
            onClick={() => onPreview(true)}>Run final validation</button>
        </div> : <p className="studio-muted">Use Export to download files for this template.</p>}
      </div>
      {previewSupported && <section className="studio-format-preview" aria-label="Formatted manuscript preview">
        <h4>Formatted manuscript preview</h4>
        <div className="studio-format-status" role="status" aria-live="polite">
          {busy === "format" ? <><span className="studio-spinner" aria-hidden="true" /><strong>Applying {profile?.name ?? "template"} and compiling</strong></> : artifact ? <>
            <strong className={`studio-format-badge is-${artifact.validation.status}`}>{artifact.validation.label}</strong>
            <small>{[artifact.measurements.page_count ? `${artifact.measurements.page_count} page${artifact.measurements.page_count === 1 ? "" : "s"}` : "",
              artifact.measurements.columns_detected ? `${artifact.measurements.columns_detected}-column body measured` : "",
              `revision ${artifact.revision.version}`, artifact.options?.final ? "final check" : "draft check"].filter(Boolean).join(" · ")}</small>
            {artifact.outdated && <small className="studio-status-warning">Settings or manuscript changed. Update the preview.</small>}
          </> : <small>{pdfPreview ? "Generate a preview to inspect the selected template." : "PDF preview is unavailable here. The supported source downloads are below."}</small>}
        </div>
        {previewUrl && frame?.url ? <iframe key={frame.url} className="studio-format-frame" title={`${profile?.name ?? "Formatted"} preview`} src={frame.url} />
          : previewUrl && frame?.error ? <div className="studio-format-empty" role="alert">{frame.error} Use Open PDF, or click Preview draft again.</div>
          : <div className="studio-format-empty">{busy === "format" ? "Compiling…" : previewUrl ? "Loading the formatted PDF…" : "The formatted PDF appears here."}</div>}
        <div className="studio-actions studio-format-downloads">
          {previewUrl && <a className="studio-button secondary" href={previewUrl} target="_blank" rel="noreferrer">Open PDF</a>}
          {previewUrl && <a className="studio-button secondary" href={previewUrl}
            download={`manuscript-${template.replaceAll("_", "-")}${artifact?.validation.status === "passed" ? "" : "-draft"}.pdf`}>Download PDF</a>}
          {previewUrl && artifact?.validation.status !== "passed" && <small>Complete final validation before submitting.</small>}
        </div>
        {(blocking.length > 0 || advisory.length > 0) && <div className="studio-format-issues">
          {blocking.length > 0 && <><h4>Must fix ({blocking.length})</h4><ul>{blocking.map(row => <li key={row.code + row.message}>{row.message}</li>)}</ul></>}
          {advisory.length > 0 && <details><summary>Advisories ({advisory.length})</summary><ul>{advisory.map(row => <li key={row.code + row.message}>{row.message}</li>)}</ul></details>}
        </div>}
      </section>}
    </div>
  </section>;
}
