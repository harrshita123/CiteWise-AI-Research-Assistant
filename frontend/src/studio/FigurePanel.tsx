import { useEffect, useState } from "react";
import type { Project } from "./model";
import { orchestraFigureUrl, orchestraRun, performRunAction, startOrchestra, type OrchestraFigure, type OrchestraRun } from "./orchestraApi";
import { friendlyReasons } from "./ManuscriptGenerator";

const blank: OrchestraFigure = { chart: "conceptual", title: "", caption: "", x: "", y: "", units: "", concepts: "", data_csv: "", assisted: false };

function FigureFields({ figure, change, modelAvailable }: { figure: OrchestraFigure; change: (value: OrchestraFigure) => void; modelAvailable: boolean }) {
  const set = <K extends keyof OrchestraFigure>(key: K, value: OrchestraFigure[K]) => change({ ...figure, [key]: value });
  return <div className="studio-stack">
    <div className="studio-pair">
      <label>Figure type<select value={figure.chart} onChange={event => set("chart", event.target.value as OrchestraFigure["chart"])}>
        <option value="conceptual">Workflow or conceptual diagram</option><option value="line">Line chart</option>
        <option value="bar">Bar chart</option><option value="scatter">Scatter plot</option><option value="distribution">Distribution</option>
      </select></label>
      <label>Figure title<input required maxLength={100} value={figure.title} onChange={event => set("title", event.target.value)} /></label>
    </div>
    {figure.chart === "conceptual" ? <label>Steps or concepts, one per line (2–6)<textarea required maxLength={400} value={figure.concepts}
      onChange={event => set("concepts", event.target.value)} /></label> : <>
      <p><small>Charts use only data you provide. CiteWise never invents values.</small></p>
      <div className="studio-pair">
        {figure.chart !== "distribution" && <label>X column<input required maxLength={60} value={figure.x} onChange={event => set("x", event.target.value)} /></label>}
        <label>{figure.chart === "distribution" ? "Value column" : "Y column"}<input required maxLength={60} value={figure.y} onChange={event => set("y", event.target.value)} /></label>
      </div>
      <label>Units<input maxLength={80} value={figure.units} onChange={event => set("units", event.target.value)} /></label>
      <label>Your data (CSV with a header row)<textarea required maxLength={16000} value={figure.data_csv} onChange={event => set("data_csv", event.target.value)} /></label>
    </>}
    <label>Caption<input value={figure.caption} maxLength={350} onChange={event => set("caption", event.target.value)} /></label>
    {modelAvailable && <label className="studio-check"><input type="checkbox" checked={figure.assisted}
      onChange={event => set("assisted", event.target.checked)} /> Suggest a caption for me to review</label>}
  </div>;
}

export default function FigurePanel({ project, accountReady, modelAvailable, syncProject, onAccepted, preset }: {
  project: Project; accountReady: boolean; modelAvailable: boolean; syncProject: (project: Project) => Promise<number>;
  onAccepted: (run: OrchestraRun) => void; preset?: OrchestraFigure;
}) {
  const [figure, setFigure] = useState(blank);
  // A suggested figure fills the form; the author still renders, previews and accepts it.
  useEffect(() => { if (preset) { setFigure({ ...blank, ...preset }); setRun(undefined); } }, [preset]);
  const [run, setRun] = useState<OrchestraRun>();
  const [error, setError] = useState("");
  const active = run?.status === "pending" || run?.status === "running";

  useEffect(() => {
    if (!active || !run) return;
    const timer = window.setInterval(async () => {
      try {
        const next = await orchestraRun(project.id, run.id);
        if (!["pending", "running"].includes(next.status)) setRun(next);
        if (next.status === "failed") setError(friendlyReasons[next.reason ?? ""] ?? "Check the data and try again.");
      } catch { /* keep polling */ }
    }, 1200);
    return () => window.clearInterval(timer);
  }, [active, project.id, run]);

  const artifact = run?.artifacts?.find(item => item.role === "figure");
  const suggestion = run?.artifacts?.find(item => item.role === "figure_plan")?.data.text;
  return <details className="studio-item" open={preset ? true : undefined}><summary>Figures and diagrams</summary>
    <form className="studio-stack" onSubmit={async event => {
      event.preventDefault();
      setError("");
      try {
        setRun(await startOrchestra(project.id, { version: await syncProject(project), task: "figure", instructions: "", venue: "article", figure }));
      } catch (failure) { setError(failure instanceof Error ? failure.message : "The figure could not be created."); }
    }}>
      <FigureFields figure={figure} change={setFigure} modelAvailable={modelAvailable} />
      <button className="studio-button secondary" disabled={!accountReady || active}>{active ? "Rendering…" : "Create figure"}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {run?.status === "awaiting_review" && artifact && <figure className="orchestra-figure">
      <img src={import.meta.env.MODE === "recording" ? artifact.data.image_url : orchestraFigureUrl(project.id, run.id)} width={720} height={430} alt={artifact.data.title ?? "Figure preview"} />
      <figcaption>{artifact.data.caption || artifact.data.title}</figcaption>
      {suggestion && <p><small>Suggested caption: {suggestion}</small></p>}
      <div className="studio-actions">
        <button type="button" className="studio-button" onClick={async () => {
          const next = await performRunAction(project.id, run.id, "review", { version: await syncProject(project), decision: "accepted" });
          setRun(next);
          onAccepted(next);
        }}>Add to manuscript export</button>
        <button type="button" className="studio-button secondary" onClick={async () =>
          setRun(await performRunAction(project.id, run.id, "review", { version: await syncProject(project), decision: "rejected" }))}>Discard</button>
      </div>
    </figure>}
    {run?.decision === "accepted" && <p role="status">Figure added. It will be included in exports.</p>}
  </details>;
}
