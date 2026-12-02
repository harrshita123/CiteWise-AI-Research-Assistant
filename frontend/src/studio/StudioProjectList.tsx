import { useState } from "react";
import { Link } from "react-router-dom";
import { stageOf, type Project } from "./model";

export function projectTitle(project: Project) {
  return project.title.trim() || project.topic.trim() || project.reference?.title || (project.mode === "new" ? "Untitled research project" : "Untitled reference project");
}

export default function StudioProjectList({ projects, onRename, onContinue, onDelete }: {
  projects: Project[];
  onRename: (id: string, title: string) => void;
  onContinue: (id: string) => void;
  onDelete: (id: string) => Promise<void>;
}) {
  const [rename, setRename] = useState<{ id: string; title: string }>();
  const [confirm, setConfirm] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");

  async function remove(id: string) {
    setDeleting(true);
    setError("");
    try {
      await onDelete(id);
      setConfirm("");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The project could not be deleted.");
    } finally {
      setDeleting(false);
    }
  }

  return <section className="studio-panel studio-stack">
    <h2>My Research Projects</h2>
    {!projects.length && <p>Projects appear here when you start a workflow.</p>}
    {projects.map(project => {
      const url = `/studio?project=${project.id}`;
      const title = projectTitle(project);
      return <article className="studio-item" key={project.id}>
        <strong><Link to={url}>{title}</Link></strong><small>{stageOf(project)}</small>
        {rename?.id === project.id ? <form className="studio-stack" onSubmit={event => {
          event.preventDefault();
          if (!rename.title.trim()) return;
          onRename(project.id, rename.title.trim());
          setRename(undefined);
        }}>
          <label>Project title<input autoFocus maxLength={300} value={rename.title} onChange={event => setRename({ id: project.id, title: event.target.value })} /></label>
          <div className="studio-project-actions">
            <button className="studio-button" disabled={!rename.title.trim()}>Save title</button>
            <button className="studio-button secondary" type="button" onClick={() => setRename(undefined)}>Cancel</button>
          </div>
        </form> : confirm === project.id ? <div className="studio-stack">
          <p>Delete this project and its drafts? Papers in your Library will still be available.</p>
          {error && <p role="alert">{error}</p>}
          <div className="studio-project-actions">
            <button type="button" className="studio-button secondary" disabled={deleting} onClick={() => void remove(project.id)}>{deleting ? "Deleting…" : "Delete project"}</button>
            <button type="button" className="studio-button secondary" disabled={deleting} onClick={() => { setConfirm(""); setError(""); }}>Cancel</button>
          </div>
        </div> : <div className="studio-project-actions">
          {project.sections.length > 0 && <Link to={url} onClick={() => onContinue(project.id)}>Continue writing</Link>}
          <button type="button" disabled={deleting} className="studio-button secondary" onClick={() => {
            setRename({ id: project.id, title });
            setConfirm("");
          }}>Rename</button>
          <button type="button" disabled={deleting} className="studio-button secondary" onClick={() => {
            setConfirm(project.id);
            setRename(undefined);
            setError("");
          }}>Delete</button>
        </div>}
      </article>;
    })}
  </section>;
}
