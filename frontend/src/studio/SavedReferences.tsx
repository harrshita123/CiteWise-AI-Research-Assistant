import { useState, type FormEvent } from "react";
import { paperFileUrl, type Paper } from "../services/papersApi";
import { sameSource, savedReferenceKey } from "./academicDiscovery";
import { safeUrl, type Project, type Source } from "./model";
import { projectTitle } from "./StudioProjectList";
import { librarySource } from "./StudioSources";

export default function SavedReferences({ ownerId, projects, papers, onReuse }: {
  ownerId: string; projects: Project[]; papers: Paper[]; onReuse: (projectId: string, source: Source) => void;
}) {
  const key = `citewise-studio-hidden-references:${ownerId}`;
  const [hidden, setHidden] = useState<string[]>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(key) ?? "[]");
      return Array.isArray(saved) ? saved.filter(item => typeof item === "string") : [];
    } catch { return []; }
  });
  const [active, setActive] = useState("");
  const owned = papers.filter(paper => paper.status === "ready").map(librarySource);
  const references: Source[] = [];
  for (const project of projects) {
    for (const source of project.candidates) {
      if (!project.approved.includes(source.id)) continue;
      const attached = source.paperId ? owned.find(paper => paper.paperId === source.paperId)
        : owned.find(paper => sameSource(source, paper));
      const entry = attached ? { ...source, ...attached, id: source.id } : source;
      const existing = references.findIndex(item => sameSource(item, entry));
      if (existing < 0) references.push(entry);
      else if (!references[existing].paperId && entry.paperId) references[existing] = entry;
    }
  }
  const visible = references.filter(source => !hidden.includes(savedReferenceKey(source)));
  if (!visible.length) return null;

  function remove(source: Source) {
    const next = [...hidden, savedReferenceKey(source)];
    try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* Hiding still works for this visit. */ }
    setHidden(next);
  }

  function reuse(event: FormEvent<HTMLFormElement>, source: Source) {
    event.preventDefault();
    const target = new FormData(event.currentTarget).get("project");
    if (typeof target === "string" && projects.some(project => project.id === target)) onReuse(target, source);
  }

  return <details className="studio-item studio-saved-references">
    <summary>Saved References ({visible.length})</summary>
    <p>Reuse saved publications in your research projects.</p>
    <ul>{visible.map(source => {
      const id = savedReferenceKey(source);
      const url = source.paperId ? paperFileUrl(source.paperId) : safeUrl(source.url);
      const verified = projects.some(project => project.references?.some(reference => reference.verified &&
        project.candidates.some(candidate => candidate.id === reference.sourceId && sameSource(candidate, source))));
      const publicationStatus = verified ? "Publication record verified" :
        /^(?:indexed_record|registry record|not checked)$/i.test(source.identity) ? "Publication not verified" :
          source.identity.replaceAll("_", " ");
      const destinations = projects.filter(project => !project.candidates.some(candidate => sameSource(candidate, source)));
      return <li key={id}>
        <strong>{source.title}</strong>
        <small>{[source.authors, source.date.match(/\d{4}/)?.[0], publicationStatus].filter(Boolean).join(" · ")}</small>
        <div className="studio-actions">
          {url && <a href={url} target="_blank" rel="noreferrer">{source.paperId ? "Open PDF" : "Open publication"}</a>}
          <button className="studio-button secondary" type="button" disabled={!destinations.length}
            onClick={() => setActive(active === id ? "" : id)} aria-expanded={active === id}>Reuse</button>
          <button className="studio-button secondary" type="button" title="Hide this reference from this browser’s list"
            aria-label={`Remove saved reference ${source.title}`} onClick={() => remove(source)}>Remove</button>
        </div>
        {active === id && <form className="studio-actions" onSubmit={event => reuse(event, source)}>
          <label>Project<select name="project" aria-label="Project" required defaultValue="">
            <option value="" disabled>Choose a project</option>
            {destinations.map(project => <option key={project.id} value={project.id}>{projectTitle(project)}</option>)}
          </select></label>
          <button className="studio-button" type="submit">Add for source review</button>
        </form>}
      </li>;
    })}</ul>
  </details>;
}
