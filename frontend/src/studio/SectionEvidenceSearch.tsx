import { useState } from "react";
import { fullTextReasons, type Project } from "./model";
import { recoverStudioEvidence, type EvidenceRecovery } from "./studioApi";
import { sameSource } from "./academicDiscovery";

/** Finds accessible publications for one section (its unsupported statements and missing evidence), lets the author
 *  approve them, then offers to expand or regenerate that section only. Sources are indexed but not added until approved. */
export default function SectionEvidenceSearch({ project, sectionId, update, syncProject, onUse, onClose }: {
  project: Project; sectionId: string; update: (patch: Partial<Project>) => void; syncProject: (project: Project) => Promise<number>;
  onUse: (action: "expand" | "regenerate") => void; onClose: () => void;
}) {
  const recording = import.meta.env.MODE === "recording";
  const [state, setState] = useState<"idle" | "searching" | "done">("idle");
  const [result, setResult] = useState<EvidenceRecovery>();
  const [chosen, setChosen] = useState<string[]>([]);
  const [added, setAdded] = useState(0);
  const [error, setError] = useState("");
  const section = project.sections.find(row => row.id === sectionId);
  async function search() {
    setState("searching");
    setError("");
    try {
      const found = await recoverStudioEvidence(project.id, await syncProject(project), 3, false, sectionId);
      const fresh = found.sources.filter(source => !project.candidates.some(row => sameSource(row, source)));
      setResult({ ...found, sources: fresh });
      setChosen(fresh.map(source => source.id));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The search did not finish. Try again.");
    } finally {
      setState("done");
    }
  }
  function approve() {
    const sources = (result?.sources ?? []).filter(source => chosen.includes(source.id));
    update({ candidates: [...project.candidates, ...sources], approved: [...project.approved, ...sources.map(source => source.id)] });
    setAdded(sources.length);
  }
  return <section className="studio-section-evidence studio-stack" aria-label={`Find stronger evidence for ${section?.title ?? "this section"}`}>
    <div className="studio-actions"><strong className="studio-grow">Find stronger evidence for “{section?.title}”</strong>
      <button type="button" className="studio-button secondary" onClick={onClose}>Close</button></div>
    {state === "idle" && <>
      <p><small>{recording ? "Review additional prepared sources for this topic. Sources are added only after you approve them." :
        "CiteWise searches academic indexes for unsupported statements and evidence gaps in this section. Only sources with accessible full text are offered."}</small></p>
      <button type="button" className="studio-button" onClick={() => void search()}>Search for this section</button></>}
    {state === "searching" && <p role="status">{recording ? "Checking prepared open-access sources…" :
      "Searching and retrieving accessible full text. This can take a few minutes…"}</p>}
    {error && <p role="alert">{error}</p>}
    {state === "done" && result && !added && (result.sources.length ? <>
      <p>{result.sources.length} accessible {result.sources.length === 1 ? "publication was" : "publications were"} found and indexed.
        Choose which to add to this project.</p>
      <ul className="studio-source-list">{result.sources.map(source => <li key={source.id}><label className="studio-check">
        <input type="checkbox" checked={chosen.includes(source.id)} onChange={event => setChosen(current => event.target.checked
          ? [...current, source.id] : current.filter(id => id !== source.id))} />
        <span><strong>{source.title}</strong><small className="studio-evidence-source-meta">
          {[source.authors, source.date.slice(0, 4), source.venue, source.doi, "Prepared indexed passage"].filter(Boolean).join(" · ")}
        </small></span></label></li>)}</ul>
      <button type="button" className="studio-button" disabled={!chosen.length} onClick={approve}>Add {chosen.length} to project</button>
    </> : recording ? <p>No more sources are available for this research topic.</p> : <p>No new accessible publications were found for this section{result.attempts.length ? ` (${result.attempts.length} tried)` : ""}.
      You can write this part yourself or add a PDF you have access to in Library.</p>)}
    {result && result.attempts.length > 0 && !added && <details><summary>Search details</summary><ul>{result.attempts.map((row, index) =>
      <li key={index}><small>{row.title} · {row.status === "evidence_indexed" ? "indexed" : fullTextReasons[row.reason ?? ""] ?? row.status.replaceAll("_", " ")}</small></li>)}</ul></details>}
    {added > 0 && <>
      <p role="status">{added} {added === 1 ? "source" : "sources"} added. Use the new evidence in this section:</p>
      <div className="studio-actions">
        <button type="button" className="studio-button" disabled={!section?.body.trim()} onClick={() => onUse("expand")}>Expand with new evidence</button>
        <button type="button" className="studio-button secondary" onClick={() => onUse("regenerate")}>Regenerate section</button>
      </div></>}
  </section>;
}
