import { useState } from "react";
import { Link } from "react-router-dom";
import { mergeExtractedMatrix, reviewCsv, reviewFor, withReviewNote, type LiteratureReview } from "./reviewMatrix";
import { SourceCard } from "./StudioSources";
import type { Project, Source } from "./model";

export function PaperActions({ source }: { source: Source }) {
  return source.paperId ? <Link to={`/research?paper=${encodeURIComponent(source.paperId)}`}>Ask this PDF</Link> : null;
}

export default function LiteratureMatrix({ project, update, readOnly = false, prepared }: {
  project: Project; update: (patch: Partial<Project>) => void; readOnly?: boolean; prepared?: LiteratureReview;
}) {
  const [label, setLabel] = useState("");
  const [message, setMessage] = useState("");
  const sources = project.candidates.filter(source => project.approved.includes(source.id));
  const review = prepared ? mergeExtractedMatrix(project.literatureReview, prepared) : reviewFor(project);
  const recording = import.meta.env.MODE === "recording";

  function download() {
    const url = URL.createObjectURL(new Blob(["\uFEFF", reviewCsv(sources, review)], { type: "text/csv;charset=utf-8;" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "citewise-literature-review.csv";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return <section className="studio-stack" aria-label="Literature review matrix">
    <div className="studio-actions studio-review-heading">
      <div className="studio-grow"><h3>Literature matrix</h3><p>{sources.length} approved {sources.length === 1 ? "paper" : "papers"}</p></div>
      <button className="studio-button secondary" type="button" disabled={!sources.length} onClick={download}>Export CSV</button>
    </div>
    {!sources.length ? <p>Approve papers in Discover to start comparing them.</p> : <>
      {!readOnly && <p>{recording ? "The table includes available evidence from approved papers. You can add or revise notes." :
        "Record your own notes after reading each paper. Use Evidence locator to save the PDF page or section you checked."}</p>}
      <div className="studio-table-scroll" tabIndex={0} role="region" aria-label="Scrollable literature matrix">
        <table className="studio-review-table">
          <thead><tr><th scope="col">Paper</th>{review.columns.map(column => <th scope="col" key={column.id}>{column.label}</th>)}</tr></thead>
          <tbody>{sources.map(source => <tr key={source.id}>
            <th scope="row"><SourceCard source={source}><PaperActions source={source} /></SourceCard></th>
            {review.columns.map(column => <td key={column.id}>{readOnly ? review.notes[source.id]?.[column.id] || "Not recorded" : <textarea
              aria-label={`${column.label} for ${source.title}`} value={review.notes[source.id]?.[column.id] ?? ""}
              placeholder={recording ? "Not established in saved evidence" : "Add a note"} maxLength={4000}
              onChange={event => update({ literatureReview: withReviewNote(review, source.id, column.id, event.target.value) })} />}</td>)}
          </tr>)}</tbody>
        </table>
      </div>
      {!readOnly && <form className="studio-actions" onSubmit={event => {
        event.preventDefault();
        const name = label.trim();
        if (!name) return;
        if (review.columns.some(column => column.label.toLowerCase() === name.toLowerCase())) {
          setMessage("A column with this name already exists.");
          return;
        }
        update({ literatureReview: { ...review, columns: [...review.columns, { id: crypto.randomUUID(), label: name }] } });
        setLabel("");
        setMessage("");
      }}>
        <label>Custom column<input value={label} maxLength={40} onChange={event => { setLabel(event.target.value); setMessage(""); }} placeholder="For example, Study population" /></label>
        <button className="studio-button secondary" type="submit" disabled={!label.trim()}>Add column</button>
      </form>}
      {message && <p role="status">{message}</p>}
    </>}
  </section>;
}
