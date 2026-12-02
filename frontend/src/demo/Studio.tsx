import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { briefFields, coverage, loadFixture, type Brief, type Fixture, type Scenario, type Section } from "./fixtures";
import { createProject, projects, renderMarkdown, save, stages, type Project } from "./studioState";

const scenarios = { social: "Social media and adolescent mental health", rag: "Retrieval-augmented generation and factual errors" };
const actions = ["Regenerate section", "Improve writing", "Expand with evidence", "Review statements", "Find stronger evidence", "Correct from evidence", "Restore previous version"];
const referenceTitle = "Deploying Large Language Models With Retrieval Augmented Generation";

export default function Studio() {
  const [params] = useSearchParams();
  const id = params.get("project");
  return id ? <OpenProject key={id} id={id} /> : <StudioHome />;
}

function StudioHome() {
  const [entry, setEntry] = useState<Project["entry"]>("new");
  const [scenario, setScenario] = useState<Scenario>("social");
  const [topic, setTopic] = useState("");
  const [method, setMethod] = useState("library");
  const [reference, setReference] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const navigate = useNavigate();

  async function create(custom = false) {
    if (busy) return;
    setBusy(true); setError("");
    try {
      const fixture = await loadFixture(scenario);
      const project = createProject(fixture, scenario, entry, custom ? topic.trim() : fixture.topic);
      if (!save(project)) throw new Error("This browser could not save the project. Enable local storage and try again.");
      navigate(`/studio?project=${project.id}`);
    } catch (failure) { setError(failure instanceof Error ? failure.message : "Could not open the example."); }
    finally { setBusy(false); }
  }

  function setMode(value: Project["entry"]) { setEntry(value); setScenario(value === "new" ? "social" : "rag"); setReference(""); }

  async function readReference(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    setReference(""); setError("");
    if (!file) return;
    if (file.size > 2_000_000 || await file.slice(0, 5).text() !== "%PDF-") {
      setError("Choose a PDF file up to 2 MB for this demo."); return;
    }
    setReference(file.name);
  }

  return <div className="demo-page"><h1>Research Studio</h1><p>Build a research brief, review sources, and edit a manuscript.</p>
    <section className="demo-card demo-flow-entry">
      <div role="group" aria-label="Writing workflow" className="demo-tabs">
        <button aria-pressed={entry === "new"} onClick={() => setMode("new")}>Start New Research</button>
        <button aria-pressed={entry === "similar"} onClick={() => setMode("similar")}>Write Similar Research Paper</button>
      </div>
      {entry === "similar" ? <>
        <h2>Select a reference</h2>
        <div className="demo-tabs" role="group" aria-label="Reference selection">
          <button aria-pressed={method === "library"} onClick={() => { setMethod("library"); setReference(""); }}>Choose from Library</button>
          <button aria-pressed={method === "upload"} onClick={() => { setMethod("upload"); setReference(""); }}>Upload PDF</button>
        </div>
        {method === "library" ? <button className="demo-button" aria-pressed={reference === referenceTitle} onClick={() => setReference(referenceTitle)}>{referenceTitle}</button> :
          <label>Reference PDF <input type="file" accept=".pdf,application/pdf" onChange={event => void readReference(event)} /></label>}
        {reference && <section className="demo-source"><h3>Prepared research direction</h3><p>{scenarios.rag}</p>
          <p>{method === "upload" ? "The upload stays in this browser. This direction uses the prepared public RAG example." : "This direction replays a saved RAG validation manuscript using related public sources."}</p></section>}
      </> : <>
        <h2>What would you like to research?</h2>
        <label>Research topic <input value={topic} onChange={event => setTopic(event.target.value)} placeholder="Enter a research topic or choose the prepared example" /></label>
        <div className="demo-source"><strong>{scenarios.social}</strong><p>Trace a narrative review using a saved validation run.</p></div>
      </>}
      <div className="demo-actions">
        <button className="demo-primary" disabled={busy || (entry === "similar" && !reference)} onClick={() => void create()}>Begin prepared example</button>
        {entry === "new" && topic.trim() && <button className="demo-button" disabled={busy} onClick={() => void create(true)}>Start a manual brief</button>}
      </div>
      {error && <p role="alert">{error}</p>}
    </section>
    <h2>Saved projects</h2>
    {projects().length === 0 && <p>Projects you open will appear here.</p>}
    <div className="demo-grid">{projects().map(project => <Link className="demo-card" key={project.id} to={`/studio?project=${project.id}`}>
      <h3>{project.title}</h3><span>{stages[project.stage]} · Saved in this browser</span>
    </Link>)}</div>
  </div>;
}

function OpenProject({ id }: { id: string }) {
  const [project, setProject] = useState(() => projects().find(row => row.id === id));
  const [fixture, setFixture] = useState<Fixture>();
  const [error, setError] = useState("");
  const scenario = project?.scenario;
  useEffect(() => {
    if (!scenario) return;
    let active = true;
    void loadFixture(scenario).then(value => { if (active) setFixture(value); },
      () => { if (active) setError("The prepared project could not be loaded. Reload to try again."); });
    return () => { active = false; };
  }, [scenario]);

  if (!project) return <div className="demo-page"><h1>Project unavailable</h1><p>Open a prepared example to save it in this browser.</p><Link to="/studio">Back to Research Studio</Link></div>;
  const current = project;
  function update(patch: Partial<Project>) {
    const next = { ...current, ...patch };
    setProject(next);
    if (!save(next)) setError("This browser could not save your changes.");
  }
  return <div className="demo-page demo-studio">
    <Link to="/studio">← Research Studio</Link><h1>{project.title}</h1>
    <nav aria-label="Research workflow" className="demo-tabs">{stages.map((label, index) =>
      <button aria-current={index === project.stage ? "step" : undefined} key={label} onClick={() => update({stage:index})}>{label}</button>)}</nav>
    {error && <p role="alert">{error}</p>}
    {!fixture ? !error && <p role="status">Loading saved research…</p> :
      project.stage === 0 ? <Understand project={project} fixture={fixture} update={update} /> :
      project.brief.topic !== fixture.topic ? <section className="demo-card"><h2>Manual research brief</h2>
        <p>This topic has no prepared research dataset. Return to Understand to edit the brief, or open a prepared example.</p><button className="demo-button" onClick={() => update({stage:0})}>Edit the brief</button></section> :
      project.stage === 1 ? <ResearchStage project={project} fixture={fixture} update={update} /> :
      project.stage === 2 ? <Writing project={project} fixture={fixture} update={update} /> :
      <Review project={project} fixture={fixture} update={update} />}
  </div>;
}

type Screen = { project: Project; fixture: Fixture; update: (patch: Partial<Project>) => void };

function Understand({ project, fixture, update }: Screen) {
  const [editing, setEditing] = useState(false);
  const manual = project.brief.topic !== fixture.topic;
  const keys = Object.keys(briefFields) as (keyof Brief)[];
  return <section className="demo-card demo-brief"><h2>Research brief</h2>
    <p>{manual ? "Manual brief. Prepared results are available for the example topic." : "Prepared from the saved validation project."}</p>
    <dl>{keys.map(key => <div key={key}><dt>{briefFields[key]}</dt><dd>{editing ? <textarea aria-label={briefFields[key]} rows={key === "researchQuestions" ? 3 : 1}
      value={project.brief[key]} onChange={event => update({brief:{...project.brief,[key]:event.target.value}})} /> : project.brief[key] || "Not specified"}</dd></div>)}</dl>
    <details><summary>Advanced details</summary><p>Results come from previously run validation projects and are replayed here.</p></details>
    <div className="demo-actions"><button className="demo-primary" onClick={() => update({stage:1})}>Continue to research</button>
      <button className="demo-button" onClick={() => setEditing(!editing)}>{editing ? "Done editing" : "Edit research direction"}</button></div>
  </section>;
}

function Matrix({ fixture }: { fixture: Fixture }) {
  return <div className="demo-table"><table><thead><tr><th>Source</th><th>Methods</th><th>Findings</th><th>Limitations</th></tr></thead>
    <tbody>{fixture.sources.filter(source => fixture.matrix[source.id]).map(source => <tr key={source.id}>
      <th>{source.title}</th>{["methods", "findings", "limitations"].map(key => <td key={key}>{fixture.matrix[source.id][key] || "Not recorded"}</td>)}
    </tr>)}</tbody></table></div>;
}

function ResearchStage({ project, fixture, update }: Screen) {
  return <section className="demo-card"><h2>Recommended research papers</h2>
    <p>Found → Full text retrieved → Indexed → Publication verified → Ready for writing</p>
    <div className="demo-source-list">{fixture.sources.map(source => <article className="demo-source" key={source.id}>
      <div><h3>{source.url ? <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a> : source.title}</h3>
        <p>{[source.authors, source.venue, source.date].filter(Boolean).join(" · ")}</p>
        <span className="demo-badge">{source.indexed ? "Full text retrieved and indexed" : "Full text not indexed"}</span>{" "}
        <span className="demo-badge">{source.verified ? "Publication verified in saved run" : "Publication verification unavailable"}</span>
        {source.indexed && source.verified && <span className="demo-badge">Ready for writing</span>}
      </div>
      <label><input type="checkbox" checked={project.approved.includes(source.id)} onChange={event => update({approved:
        event.target.checked ? [...project.approved, source.id] : project.approved.filter(id => id !== source.id)})} /> Approved</label>
    </article>)}</div>
    <details><summary>Research gaps</summary><ul>{fixture.gaps.map(gap => <li key={gap}>{gap}</li>)}</ul></details>
    <details><summary>Literature comparison matrix</summary><Matrix fixture={fixture} /></details>
    <details><summary>Generated outline</summary><ol>{fixture.sections.map(s => <li key={s.id}>{s.title}</li>)}<li>References</li></ol></details>
    <button className="demo-primary" disabled={!project.approved.length} onClick={() => update({stage:2})}>Approve direction and start writing</button>
  </section>;
}

function Evidence({ project, fixture, section }: { project: Project; fixture: Fixture; section: Section }) {
  if (!section.body.trim()) return null;
  const data = coverage({ ...fixture, claims: fixture.claims.filter(claim => project.approved.includes(claim.sourceId)) }, section);
  if (data.percent === null && !data.removed) return null;
  return <details className="demo-evidence">
    <summary aria-label={`Evidence coverage for ${section.title}`}>{data.percent === null ? "Evidence" : `${data.percent}%`}</summary>
    <div className="demo-popover"><h3>Evidence coverage</h3>
      <p>{data.support.length} of {data.assessed.length} assessed factual statements fully supported by {data.papers} supporting papers.</p>
      <p>{data.partial.length} partially supported · {data.unsupported} unsupported or conflicting · {data.removed} removed</p>
      {data.percent !== null && <p>Calculation: ({data.support.length} ÷ {data.assessed.length}) × 100 = {data.percent}% (rounded).</p>}
      <small>Evidence coverage is not a statistical confidence interval or a guarantee of factual accuracy.</small>
      <details><summary>Supporting passages</summary>{data.assessed.map((claim, index) => <blockquote key={index}>
        {claim.supportingQuote || "No verbatim quotation was saved for this record."} <small>{fixture.sources.find(row => row.id === claim.sourceId)?.title} · {claim.locator}</small>
      </blockquote>)}</details>
    </div>
  </details>;
}

function Writing({ project, fixture, update }: Screen) {
  const preview = project.sections.find(row => row.id === project.current) ?? project.sections[0];
  const [outline, setOutline] = useState(true);
  const [assistant, setAssistant] = useState(true);
  const [progress, setProgress] = useState("");
  const [working, setWorking] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const latest = useRef({ project, update });
  latest.current = { project, update };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const sourceSelectionMatches = fixture.sources.every(source => project.approved.includes(source.id));

  function write(body: string, original: Section) {
    const current = latest.current.project;
    latest.current.update({ sections: current.sections.map(row => row.id === original.id ? { ...row, body } : row),
      history: { ...current.history, [original.id]: [...current.history[original.id] ?? [], original.body].slice(-8) } });
  }
  function generate() {
    if (working || !sourceSelectionMatches) return;
    setWorking(true); setProgress("Replaying saved manuscript…");
    const missing = project.sections.filter(section => !section.body.trim()
      && fixture.sections.some(saved => saved.id === section.id && saved.body.trim()));
    let index = 0;
    const next = () => {
      const current = latest.current.project;
      const item = missing[index++];
      const saved = fixture.sections.find(row => row.id === item?.id);
      if (saved && !current.sections.find(row => row.id === saved.id)?.body.trim()) {
        latest.current.update({ sections: current.sections.map(row => row.id === saved.id ? saved : row),
          ...(index === missing.length && { completeReplay: true }) });
      }
      setProgress(`Prepared sections restored · ${index} of ${missing.length}`);
      if (index < missing.length) timer.current = window.setTimeout(next, 190);
      else { setWorking(false); setProgress("Saved manuscript restored"); }
    };
    if (missing.length) timer.current = window.setTimeout(next, 190);
    else { setWorking(false); setProgress("The saved manuscript is already open."); }
  }
  function action(name: string) {
    if (!preview || working) return;
    if (name === "Restore previous version") {
      const items = project.history[preview.id] ?? [];
      if (!items.length) { setProgress("No previous version is saved for this section."); return; }
      update({ sections: project.sections.map(row => row.id === preview.id ? {...row, body: items.at(-1)!} : row),
        history: {...project.history, [preview.id]: items.slice(0, -1)} });
      setProgress("Previous section version restored."); return;
    }
    setWorking(true); setProgress("Opening saved section result…");
    timer.current = window.setTimeout(() => {
      const saved = fixture.sections.find(row => row.id === preview.id)!;
      if (name === "Regenerate section" && sourceSelectionMatches && saved.body) {
        if (saved.body !== preview.body) write(saved.body, preview);
        setProgress("Prepared section replayed. No live generation.");
      } else if (name === "Review statements" || name === "Find stronger evidence") {
        const records = coverage(fixture, preview);
        setAssistant(true); setProgress(records.assessed.length ? "Saved claim and passage records are open in Research assistant." : "This text has no saved claim review.");
      } else {
        const revision = fixture.revisions.find(item => item.sectionId === preview.id && item.original && item.revised && preview.body.includes(item.original));
        if (revision && sourceSelectionMatches) { write(preview.body.replace(revision.original, revision.revised), preview); setProgress("Validated revision replayed."); }
        else setProgress("No validated replay is available for this action and section.");
      }
      setWorking(false);
    }, 300);
  }
  return <section className="demo-writing">
    <div className="demo-writing-header demo-card">
      <div><b>Manuscript</b> <small>· Saved in this browser</small></div>
      <div className="demo-actions"><button className="demo-button" aria-expanded={outline} onClick={() => setOutline(!outline)}>Outline</button>
        <button className="demo-button" aria-expanded={assistant} onClick={() => setAssistant(!assistant)}>Research assistant</button>
        <button className="demo-primary" disabled={working || !sourceSelectionMatches} onClick={generate}>Generate Full Manuscript</button></div>
      {!sourceSelectionMatches && <p>The saved manuscript uses the original source selection. Restore that selection to replay.</p>}
      {progress && <p role="status">{progress}</p>}
    </div>
    <div className="demo-editor-layout">
      {outline && <aside className="demo-card demo-outline"><h3>Manuscript outline</h3>{project.sections.map(section => <div key={section.id}>
        <button className="demo-plain" aria-current={section.id === preview?.id ? "true" : undefined} onClick={() => update({current:section.id})}>{section.title}</button>
        <Evidence project={project} fixture={fixture} section={section} />
      </div>)}</aside>}
      <article className="demo-card demo-document">
        <input aria-label="Manuscript title" className="demo-title-input" value={project.title} onChange={event => update({title:event.target.value})} />
        {preview && <><div className="demo-section-heading"><h2>{preview.title}</h2><Evidence project={project} fixture={fixture} section={preview} /></div>
          <textarea aria-label="Section text" disabled={working} rows={13} value={preview.body} placeholder="Generate the prepared draft or write here."
            onChange={event => update({sections:project.sections.map(row => row.id === preview.id ? {...row, body:event.target.value} : row)})} />
          <div className="demo-actions"><small>{preview.body.trim() ? preview.body.trim().split(/\s+/).length : 0} words in this section</small>
            <label>Section actions <select aria-label="Section actions" disabled={working} value="" onChange={event => action(event.target.value)}><option value="" disabled>Choose an action</option>
              {actions.map(item => <option key={item}>{item}</option>)}</select></label></div></>}
      </article>
      {assistant && <aside className="demo-card demo-assistant"><h3>Research assistant</h3><p>Saved evidence for this section</p>
        {preview && coverage(fixture, preview).assessed.filter(claim => project.approved.includes(claim.sourceId)).slice(0, 4).map((claim, index) =>
          <blockquote key={index}>{claim.supportingQuote || "No verbatim quotation was saved for this record."}<small>{fixture.sources.find(source => source.id === claim.sourceId)?.title} · {claim.locator}</small></blockquote>)}
        {preview && !coverage(fixture, preview).assessed.length && <p>No saved assessments for this text.</p>}
      </aside>}
    </div><button className="demo-button" disabled={working} onClick={() => update({stage:3})}>Review & Export</button>
  </section>;
}

function Review({ project, fixture, update }: Screen) {
  const written = project.sections.filter(section => section.body.trim());
  const assessed = written.map(section => coverage({ ...fixture, claims: fixture.claims.filter(claim => project.approved.includes(claim.sourceId)) }, section));
  const verified = fixture.sources.filter(source => source.verified && project.approved.includes(source.id));
  const modified = fixture.sections.some(saved => project.sections.find(row => row.id === saved.id)?.body !== saved.body)
    || fixture.sources.some(source => !project.approved.includes(source.id))
    || project.title !== fixture.title || project.citationStyle !== "numeric";
  const support = assessed.reduce((sum, row) => sum + row.support.length, 0);
  const total = assessed.reduce((sum, row) => sum + row.assessed.length, 0);
  const reviewStatus = !modified && fixture.verification === "complete" ? "Saved review complete" : "Draft needs review";
  function markdown() {
    const url = URL.createObjectURL(new Blob([renderMarkdown(project, fixture)], { type:"text/markdown;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url; link.download = "citewise-manuscript.md"; link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 500);
  }
  const exports = project.scenario === "rag" ? [
    ["PDF", "manuscript.pdf"], ["DOCX", "manuscript.docx"], ["LaTeX", "manuscript.tex"],
    ["BibTeX", "references.bib"], ["Source archive", "manuscript-source.zip"],
  ] : [["DOCX", "manuscript.docx"]];
  return <section className="demo-card demo-review"><h2>Manuscript readiness</h2><span className="demo-badge">{reviewStatus}</span>
    <div className="demo-grid"><div><strong>{written.length} / {project.sections.length}</strong><span>Sections written</span></div>
      <div><strong>{total ? `${Math.round(100 * support / total)}%` : "Pending"}</strong><span>Saved evidence coverage</span></div>
      <div><strong>{verified.length}</strong><span>Verified references</span></div></div>
    <details><summary>Section review</summary>{written.map(section => <div className="demo-section-heading" key={section.id}><h3>{section.title}</h3>
      <Evidence project={project} fixture={fixture} section={section} /></div>)}</details>
    <details><summary>References</summary><ol>{verified.map(source => <li key={source.id}>{source.reference}</li>)}</ol></details>
    <details><summary>Literature comparison table</summary><Matrix fixture={fixture} /></details>
    <details><summary>Source-selection diagram</summary><div className="demo-flow-diagram">
      <span>{fixture.sources.length} saved candidates</span><span aria-hidden="true">→</span><span>{fixture.sources.filter(source => source.indexed).length} indexed</span><span aria-hidden="true">→</span><span>{verified.length} verified and approved</span></div></details>
    <details><summary>Suggested figures and diagrams</summary><p>The saved source-selection counts can be shown as a workflow diagram. This recording has no approved research figure attachments.</p></details>
    <h2>Export</h2>
    <label>Citation style <select aria-label="Citation style" value={project.citationStyle} onChange={event => update({citationStyle:event.target.value === "none" ? "none" : "numeric"})}><option value="numeric">Numbered citations</option><option value="none">References only</option></select></label>
    <label>AI assistance disclosure <textarea rows={2} value={project.disclosure} onChange={event => update({disclosure:event.target.value})} /></label>
    <div className="demo-actions"><button className="demo-primary" disabled={!written.length} onClick={markdown}>Download Markdown</button>
      {exports.map(([label, file]) => <a className="demo-button" download href={`/demo/${project.scenario}-${file}`} key={file}>Saved {label}</a>)}</div>
    <p>Saved files are the original validation exports. Markdown reflects edits and selected citation style and is labeled as a demo draft.</p>
  </section>;
}
