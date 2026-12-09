import type { Project } from "./model";
import type { OrchestraRun } from "./orchestraApi";
import { GATE_CHECKS, type AttemptSummary } from "./originality";

type Props = { timeline: AttemptSummary[]; project: Project; run?: OrchestraRun; onWrite: (sectionId?: string) => void };

/** The automatic revision attempts of one run, from its stage artifacts (shown inside a collapsed detail). */
export default function OriginalityTimeline({ timeline, project, run, onWrite }: Props) {
  return <section className="studio-originality-timeline" aria-label="Automatic revision">
      <h3>Automatic revision</h3>
      <ol>{timeline.map(row => <li key={row.attempt}>
        <strong>{row.attempt === 0 ? "First check" : `After revision ${row.attempt}`}</strong>
        <span>{row.adjusted ?? "n/a"}% textual similarity{row.words ? ` of ${row.words} words` : ""} · {row.openIssues} open issues</span>
        {row.gate.length > 0 && <ul>{row.gate.map(gate => <li key={gate.section} className={gate.accepted ? "is-accepted" : "is-rejected"}>
          {project.sections.find(item => item.id === gate.section)?.title ?? "Section"}: {gate.accepted ? "rewrite kept every checked finding"
            : `rewrite rolled back (lost ${gate.failed.map(name => GATE_CHECKS[name] ?? name).join(", ")})`}
        </li>)}</ul>}
        {row.passages.length > 0 && <ul>{row.passages.map(passage => <li key={passage.target}
          className={passage.accepted ? "is-accepted" : "is-rejected"}>
          {project.sections.find(item => item.id === passage.section)?.title ?? "Section"}: {passage.accepted
            ? "verified revision applied"
            : `original passage kept (${passage.reason.replaceAll("_", " ")})`}
          {Boolean(passage.attribution_issues_resolved) && <small>Attribution issues resolved: {passage.attribution_issues_resolved}</small>}
          {Boolean(passage.diagnostics?.rules.length) && <small>
            {passage.diagnostics?.stage.replaceAll("_", " ")} · {passage.diagnostics?.rules.map(rule => rule.rule_id.replaceAll("_", " ")).join(", ")}
          </small>}
          {passage.author_action === "scientific_claim_review" && <>
            <p>Check the scientific claim against approved sources before revising for originality. After editing, verify the revised claim and run the similarity check again.</p>
            <button type="button" className="studio-button secondary" onClick={() => onWrite(passage.section)}>Review claim in Write</button>
          </>}
          {passage.evidence_checks?.map(check => <div key={check.claim_id}>
            <small>{check.rules.length ? "Evidence requires author review" : check.retrieval === "indexed_bundle" ? "Evidence recovered across indexed passages" : "Evidence preflight passed"}</small>
            {check.claim_text && <blockquote>{check.claim_text}</blockquote>}
            {check.review_passages?.map(item => <blockquote key={item.quote}>
              {item.quote}
              <small>{project.candidates.find(source => source.id === item.source_id)?.title ?? "Approved source"} · location {item.locator}</small>
            </blockquote>)}
            {check.experiment_locations?.length ? <small>Indexed experiment locations {check.experiment_locations.join(", ")}</small> : null}
            {check.components?.map(component => <small key={component.component}>
              {component.component.replaceAll("_", " ")} · {component.status}
              {component.passages.map(item => item.locator ? ` · location ${item.locator}` : "").join("")}
              {component.rules.length ? ` · ${component.rules.map(rule => rule.replaceAll("_", " ")).join(", ")}` : ""}
            </small>)}
            {check.passages?.map(item => <small key={item.passage_id}>
              {project.candidates.find(source => source.id === item.source_id)?.title ?? "Approved source"}{item.locator ? ` · location ${item.locator}` : ""}
            </small>)}
            {check.conflicts?.map((item, index) => <small key={`${item.passage_id}-${index}`}>Conflicting evidence at location {item.locator}</small>)}
          </div>)}
        </li>)}</ul>}
        {row.stopped && <small>Stopped: {row.stopped === "revision_limit" ? "attempt limit reached" : row.stopped === "revision_budget" ? "model budget" : row.stopped === "automatic_revision_disabled" ? "automatic revision disabled" : row.stopped === "no_safe_passages" ? "remaining passages need review" : "author text"}</small>}
      </li>)}</ol>
      {run && <p className="studio-muted">{run.dispatches} model calls for this run{run.created && run.updated ? ` · ${Math.max(1, Math.round((Date.parse(run.updated) - Date.parse(run.created)) / 60000))} min` : ""}.</p>}
    </section>;
}
