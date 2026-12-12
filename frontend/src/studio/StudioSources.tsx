import { useEffect, useState, type FormEvent } from "react";
import { getPaper, listPapers, paperFileUrl, paperTitle, type Paper } from "../services/papersApi";
import { fullTextNote, safeUrl, studioLog, type Project, type Source } from "./model";

export function librarySource(paper: Paper): Source {
  const identity = paper.publication_identity;
  return {
    id: paper.id, title: paperTitle(paper), authors: identity?.authors?.join(", ") ?? "",
    date: identity?.year?.toString() ?? "", url: safeUrl(identity?.source_url ?? ""),
    doi: identity?.doi, venue: identity?.venue, abstract: identity?.abstract,
    identity: identity?.status?.replaceAll("_", " ") ?? "Not checked", provenance: "Library", paperId: paper.id,
  };
}

export function useStudioLibrary(operation: string) {
  const [papers, setPapers] = useState<Paper[]>([]);
  const [state, setState] = useState("loading");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let cancelled = false;
    const request = crypto.randomUUID();
    async function load() {
      setState("loading");
      studioLog("library lookup", "started", operation, request);
      try {
        const collected: Paper[] = [];
        for (let offset = 0; !cancelled; offset += 50) {
          const batch = await listPapers(offset, 50, undefined, crypto.randomUUID());
          collected.push(...batch);
          if (batch.length < 50) break;
        }
        if (cancelled) return;
        setPapers(collected);
        setState("ready");
        studioLog("library lookup", "success", operation, request, { papers: collected.length });
      } catch {
        if (!cancelled) {
          setState("failed");
          studioLog("library lookup", "failed", operation, request);
        }
      }
    }
    void load();
    return () => { cancelled = true; };
  }, [operation, revision]);
  return { papers, state, refresh: () => setRevision(value => value + 1) };
}

/** A library source saved under its file name is shown by its publication title (display only; the project is unchanged). */
function useDisplayTitle(source: Source) {
  const [title, setTitle] = useState(source.title);
  useEffect(() => {
    setTitle(source.title);
    if (!source.paperId || !/\.pdf$/i.test(source.title)) return;
    let active = true;
    getPaper(source.paperId, 0, 1).then(detail => {
      if (active && detail.paper.filename === source.title) setTitle(paperTitle(detail.paper));
    }).catch(() => undefined);
    return () => { active = false; };
  }, [source.paperId, source.title]);
  return title;
}

export function SourceCard({ source, children }: { source: Source; children?: React.ReactNode }) {
  const url = safeUrl(source.url);
  const pdf = safeUrl(source.pdfUrl ?? "");
  const title = useDisplayTitle(source);
  return <article className="studio-item">
    <strong>{title}</strong>
    <small>{[source.authors, source.date, source.venue, source.publicationType?.replaceAll("-", " "),
      source.providers?.join(" / ") || source.provenance, source.identity].filter(Boolean).join(" · ")}</small>
    {source.doi && <small>DOI {source.doi}</small>}
    {fullTextNote(source) && <small className="studio-muted">{fullTextNote(source)}</small>}
    <div className="studio-actions">
      {pdf && <a href={pdf} target="_blank" rel="noreferrer">Open-access PDF</a>}
      {url && <a href={url} target="_blank" rel="noreferrer">Publication record</a>}
      {source.paperId && <a href={paperFileUrl(source.paperId)} target="_blank" rel="noreferrer">Original PDF</a>}
      {children}
    </div>
  </article>;
}

export function SourceWorkspace({ project, update, papers, approveOnly = false }: {
  project: Project; update: (patch: Partial<Project>) => void; papers: Paper[]; approveOnly?: boolean;
}) {
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState(false);
  const [sourceError, setSourceError] = useState("");
  const [showManual, setShowManual] = useState(false);
  const matches = papers.filter(paper => {
    const source = librarySource(paper);
    return [source.title, source.authors, source.date].join(" ").toLowerCase().includes(query.trim().toLowerCase());
  });
  function add(source: Source) {
    if (project.candidates.some(item => item.id === source.id || (source.url && source.url === item.url))) return;
    update({ candidates: [...project.candidates, source] });
  }
  function addManual(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const title = String(data.get("title") ?? "").trim();
    const url = safeUrl(String(data.get("url") ?? ""));
    if (!title || !url) {
      setSourceError("Enter a title and a public HTTP or HTTPS source link.");
      return;
    }
    add({
      id: crypto.randomUUID(), title, url, authors: String(data.get("authors") ?? "").trim(),
      date: String(data.get("date") ?? "").trim(), identity: "User supplied · identity not checked", provenance: "Manually added",
    });
    event.currentTarget.reset();
    setSourceError("");
  }
  return <div className="studio-stack">
    {!approveOnly && <>
      <p>Search your CiteWise library or add a publication record you found.</p>
      <form className="studio-actions" onSubmit={event => {
        event.preventDefault();
        setSearched(true);
        studioLog("academic discovery", "library search", project.id, crypto.randomUUID(), { matches: matches.length });
      }}>
        <label className="studio-grow">Search library<input value={query} onChange={event => { setQuery(event.target.value); setSearched(false); }} placeholder="Title, author, or year" /></label>
        <button className="studio-button secondary" type="submit">Search</button>
      </form>
      {searched && (matches.length ? <div className="studio-results">{matches.map(paper => <SourceCard key={paper.id} source={librarySource(paper)}>
        <button type="button" className="studio-button secondary" disabled={project.candidates.some(source => source.id === paper.id)} onClick={() => add(librarySource(paper))}>Add to review</button>
      </SourceCard>)}</div> : <p role="status">No matching library papers.</p>)}
      <button className="studio-button secondary" type="button" onClick={() => setShowManual(value => !value)}>{showManual ? "Hide source form" : "Add a source by URL"}</button>
      {showManual && <form className="studio-stack studio-item" onSubmit={addManual}>
        <label>Publication title<input name="title" required /></label>
        <label>Source URL<input name="url" type="url" required /></label>
        <div className="studio-pair"><label>Authors<input name="authors" /></label><label>Publication date<input name="date" /></label></div>
        {sourceError && <p role="alert">{sourceError}</p>}
        <button type="submit" className="studio-button secondary">Add to review</button>
      </form>}
    </>}
    <h3>Review sources</h3>
    {project.candidates.length === 0 && <p>Sources you add will appear here for approval.</p>}
    {project.candidates.map(source => <SourceCard key={source.id} source={source}>
      <label className="studio-check"><input type="checkbox" checked={project.approved.includes(source.id)} onChange={event => update({
        approved: event.target.checked ? [...project.approved, source.id] : project.approved.filter(id => id !== source.id),
        ...(!event.target.checked && { claims: project.claims.map(claim => claim.sourceId === source.id ? { ...claim, status: "Not checked" as const } : claim) }),
      })} /> Approve for this project</label>
    </SourceCard>)}
    {!approveOnly && project.approved.length > 1 && <label>Compare findings in approved sources<textarea value={project.comparison} onChange={event => update({ comparison: event.target.value })} /></label>}
  </div>;
}
