import { useEffect, useState } from "react";
import type { ManuscriptTable, Project } from "./model";
import type { OrchestraFigure } from "./orchestraApi";
import { getVisualSuggestions, type VisualSuggestions } from "./studioApi";

/** Figures and tables CiteWise can build from the project's own records; the author accepts, previews or removes each. */
export default function SuggestedVisuals({ project, update, accountReady, onUseFigure, onPrepared }: {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean;
  onUseFigure: (figure: OrchestraFigure) => void;
  onPrepared?: (data: VisualSuggestions) => void;
}) {
  const [suggested, setSuggested] = useState<VisualSuggestions>();
  const [error, setError] = useState("");
  const literatureKey = JSON.stringify(project.literatureReview?.notes ?? {}).length + ":" + project.approved.length;
  useEffect(() => {
    if (!accountReady) return;
    let active = true;
    getVisualSuggestions(project.id).then(result => {
      if (!active) return;
      setSuggested(result);
      onPrepared?.(result);
    })
      .catch(() => { if (active) setError("Suggestions are unavailable right now."); });
    return () => { active = false; };
  }, [accountReady, project.id, literatureKey, onPrepared]);
  const saved = (id: string) => project.tables?.find(table => table.id === id);
  const [editing, setEditing] = useState<string>();
  function decide(table: ManuscriptTable, accepted: boolean) {
    update({ tables: [...(project.tables ?? []).filter(row => row.id !== table.id), { ...table, accepted, dismissed: !accepted }] });
  }
  function edit(table: ManuscriptTable, patch: Partial<ManuscriptTable>) {
    const current = saved(table.id) ?? table;
    update({ tables: [...(project.tables ?? []).filter(row => row.id !== table.id), { ...table, ...current, ...patch }] });
  }
  const dismissed = new Set(project.dismissedVisuals ?? []);
  const tables = (suggested?.tables ?? []).filter(table => !saved(table.id)?.dismissed);
  const figures = (suggested?.figures ?? []).filter(figure => !dismissed.has(figure.id));
  if (!suggested && !error) return null;
  return <section className="studio-stack" aria-label="Suggested figures and tables">
    {error && <p role="status">{error}</p>}
    {suggested && !tables.length && !figures.length && <p>Nothing to suggest yet: a comparison table needs two studies with extracted details.</p>}
    {tables.map(suggestion => {
      const table = { ...suggestion, ...saved(suggestion.id) };
      const accepted = table.accepted;
      return <article key={table.id} className="studio-stack studio-visual">
        <div><strong>{table.title}</strong> <span className="studio-visual-kind">Table from extracted evidence</span></div>
        {editing === table.id ? <div className="studio-stack">
          <label>Title<input maxLength={200} value={table.title} onChange={event => edit(table, { title: event.target.value })} /></label>
          <label>Caption<textarea maxLength={600} rows={3} value={table.caption} onChange={event => edit(table, { caption: event.target.value })} /></label>
        </div> : <small>{table.caption}</small>}
        {suggestion.section && <small>Placement: after “{suggestion.section}”</small>}
        <div className="studio-table-scroll"><table className="studio-suggested-table">
          <thead><tr>{table.columns.map(column => <th key={column}>{column}</th>)}</tr></thead>
          <tbody>{table.rows.map((row, index) => <tr key={index}>{row.map((cell, column) => <td key={column}>{cell}</td>)}</tr>)}</tbody>
        </table></div>
        <div className="studio-actions">
          {accepted ? <span role="status">Included in exports.</span> :
            <button type="button" className="studio-button" onClick={() => decide(table, true)}>Include</button>}
          <button type="button" className="studio-button secondary" onClick={() => setEditing(editing === table.id ? undefined : table.id)}>
            {editing === table.id ? "Done" : "Edit"}</button>
          <button type="button" className="studio-button secondary" onClick={() => decide(table, false)}>{accepted ? "Remove" : "Dismiss"}</button>
        </div>
      </article>;
    })}
    {figures.map(figure => <article key={figure.id} className="studio-stack studio-visual">
      <div><strong>{figure.title}</strong> <span className="studio-visual-kind">{figure.nature === "conceptual"
        ? "Conceptual diagram · not an empirical finding" : "Diagram from your project records"}</span></div>
      <small>{figure.caption}</small>
      {figure.section && <small>Suggested section: {figure.section}</small>}
      <ol>{figure.concepts.split("\n").map(step => <li key={step}>{step}</li>)}</ol>
      <div className="studio-actions">
        <button type="button" className="studio-button secondary" onClick={() => {
          const { chart, title, caption, x, y, units, data_csv, concepts, assisted } = figure;
          onUseFigure({ chart, title, caption, x, y, units, data_csv, concepts, assisted });
        }}>Edit and preview</button>
        <button type="button" className="studio-button secondary" onClick={() => update({ dismissedVisuals: [...dismissed, figure.id] })}>Dismiss</button>
      </div>
    </article>)}
    {suggested?.charts_note && <p><small>{suggested.charts_note}</small></p>}
  </section>;
}
