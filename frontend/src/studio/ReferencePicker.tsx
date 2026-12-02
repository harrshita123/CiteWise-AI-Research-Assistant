import { useId, useState } from "react";
import type { Paper } from "../services/papersApi";
import type { Source } from "./model";

export type ReferenceChoice = { type: "library"; id: string } | { type: "upload"; file: File };

export default function ReferencePicker({ papers, reference, pendingId, busy, libraryState, refresh, suggestedPapers, onChoose }: {
  papers: Paper[];
  reference: Source | null;
  pendingId: string;
  busy: boolean;
  libraryState: string;
  refresh: () => void;
  suggestedPapers?: string[];
  onChoose: (choice: ReferenceChoice) => void;
}) {
  const [mode, setMode] = useState<"library" | "upload">("library");
  const [fileName, setFileName] = useState("");
  const group = useId();
  const selected = pendingId || reference?.paperId || "";
  const selectable = papers.filter(paper => paper.status !== "failed" && paper.status !== "not_research");

  return <fieldset className="studio-reference-picker studio-stack" disabled={busy}>
    <legend>Reference paper</legend>
    <div className="studio-reference-options" role="group" aria-label="Reference source">
      <button type="button" aria-pressed={mode === "library"} aria-controls={group} onClick={() => setMode("library")}>Choose from Library</button>
      <button type="button" aria-pressed={mode === "upload"} aria-controls={group} onClick={() => setMode("upload")}>Upload PDF</button>
    </div>
    <div id={group} className="studio-stack">
    {mode === "library" ? <>
      <label>Library paper<select value={selected} onChange={event => {
        if (event.target.value) onChoose({ type: "library", id: event.target.value });
      }}>
        <option value="" disabled>Choose a paper</option>
        {selected && !selectable.some(paper => paper.id === selected) &&
          <option value={selected}>{reference?.paperId === selected ? reference.title : "Selected paper"}</option>}
        {selectable.map(paper => <option key={paper.id} value={paper.id}>{paper.filename}{suggestedPapers?.includes(paper.id) ? " · Prepared demo reference" : ""}{paper.status === "processing" ? " (processing)" : ""}</option>)}
      </select></label>
      {libraryState === "failed" && <button type="button" className="studio-button secondary" onClick={refresh}>Retry loading Library</button>}
    </> : <label>Choose a PDF<input type="file" accept=".pdf,application/pdf" onChange={event => {
      const file = event.target.files?.[0];
      event.target.value = "";
      if (file) {
        setFileName(file.name);
        onChoose({ type: "upload", file });
      }
    }} />{fileName && <small>{fileName}</small>}</label>}
    </div>
  </fieldset>;
}
