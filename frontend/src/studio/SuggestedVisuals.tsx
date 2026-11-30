import { useEffect, useState } from "react";
import type { ManuscriptTable, Project } from "./model";
import type { OrchestraFigure } from "./orchestraApi";
import { getVisualSuggestions, type VisualSuggestions } from "./studioApi";

/** Figures and tables CiteWise can build from the project's own records; the author accepts, previews or removes each. */
export default function SuggestedVisuals({ project, update, accountReady, onUseFigure }: {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean;
  onUseFigure: (figure: OrchestraFigure) => void;
}) {
  const [suggested, setSuggested] = useState<VisualSuggestions>();
  const [error, setError] = useState("");
  const literatureKey = JSON.stringify(project.literatureReview?.notes ?? {}).length + ":" + project.approved.length;
  useEffect(() => {
    if (!accountReady) return;
    let active = true;
    getVisualSuggestions(project.id).then(result => { if (active) setSuggested(result); })
      .catch(() => { if (active) setError("Suggestions are unavailable right now."); });
    return () => { active = false; };
  }, [accountReady, project.id, literatureKey]);
  const saved = (id: string) => project.tables?.find(table => table.id === id);
  function decide(table: ManuscriptTable, accepted: boolean) {
    update({ tables: [...(project.tables ?? []).filter(row => row.id !== table.id), { ...table, accepted, dismissed: !accepted }] });
  }
  const tables = (suggested?.tables ?? []).filter(table => !saved(table.id)?.dismissed);
  if (!suggested && !error) return null;
  return <section className="studio-item studio-stack" aria-label="Suggested figures and tables">
    <h3>Suggested figures and tables</h3>
    {error && <p role="status">{error}</p>}
    {suggested && !tables.length && !suggested.figures.length && <p>Nothing to suggest yet: a comparison table needs two studies with extracted details.</p>}
    {tables.map(table => {
      const accepted = saved(table.id)?.accepted;
      return <article key={table.id} className="studio-stack">
        <strong>{table.title}</strong><small>{table.caption}</small>
        <div className="studio-table-scroll"><table className="studio-suggested-table">
          <thead><tr>{table.columns.map(column => <th key={column}>{column}</th>)}</tr></thead>
          <tbody>{table.rows.map((row, index) => <tr key={index}>{row.map((cell, column) => <td key={column}>{cell}</td>)}</tr>)}</tbody>
        </table></div>
        <div className="studio-actions">
          {accepted ? <span role="status">Included in exports after the comparative section.</span> :
            <button type="button" className="studio-button" onClick={() => decide(table, true)}>Include table</button>}
          <button type="button" className="studio-button secondary" onClick={() => decide(table, false)}>{accepted ? "Remove" : "Dismiss"}</button>
        </div>
      </article>;
    })}
    {suggested?.figures.map(figure => <article key={figure.id} className="studio-stack">
      <strong>{figure.title}</strong><small>{figure.caption}</small>
      <ol>{figure.concepts.split("\n").map(step => <li key={step}>{step}</li>)}</ol>
      <div className="studio-actions"><button type="button" className="studio-button secondary" onClick={() => onUseFigure(figure)}>
        Preview this diagram</button></div>
    </article>)}
  </section>;
}
