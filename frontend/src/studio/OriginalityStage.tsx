import { useCallback, useEffect, useRef, useState } from "react";
import type { Project } from "./model";
import { orchestraRun, orchestraRuns, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { decideMatch, originalityHistory, originalityReport, runOriginalityCheck, type ReportHistoryRow } from "./originalityApi";
import { attemptTimeline, GATE_CHECKS, headline, highlightSegments, matchesBySection, METHOD_LABELS, OPEN_STATES, openMatches,
  originalityStageLabel, similarityText, type OriginalityMatch, type OriginalityReport } from "./originality";
import { isActive } from "./runSync";
import ClaimCorrection from "./ClaimCorrection";
import ScientificReview from "./ScientificReview";
import { getStudioProject } from "./studioApi";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onWrite: (sectionId?: string) => void; onFormat: () => void;
};

const ORIGINALITY_ROLES = new Set(["originality_check", "originality_literature", "originality_outline"]);
const severityLabel = { high: "High", medium: "Medium", low: "Low" } as const;

function runLabel(run: OrchestraRun, project: Project) {
  const role = run.stages[run.cursor];
  const attempt = run.stage_attempts?.[run.cursor];
  const action = run.stage_actions?.[run.cursor];
  const section = project.sections.find(item => item.id === run.stage_sections?.[run.cursor]);
  const label = originalityStageLabel(role, attempt, action);
  if (label) return section ? `${label} · ${section.title}` : label;
  if (role === "final_verify") return attempt ? "Verifying supporting evidence again" : "Verifying supporting evidence";
  if (role === "references") return "Preparing references";
  return "Writing your manuscript";
}

/** The revision run to follow: an originality revision job, or a manuscript job currently in its originality stages. */
function followed(runs: OrchestraRun[]) {
  return runs.filter(run => run.task === "originality_revision" || (run.task === "manuscript" && run.stages.some(role => ORIGINALITY_ROLES.has(role))))
    .sort((a, b) => String(b.updated ?? b.created ?? "").localeCompare(String(a.updated ?? a.created ?? "")))[0];
}

export default function OriginalityStage({ project, update, accountReady, syncProject, adoptServerCopy, onWrite, onFormat }: Props) {
  const [report, setReport] = useState<OriginalityReport>();
  const [history, setHistory] = useState<ReportHistoryRow[]>([]);
  const [run, setRun] = useState<OrchestraRun>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [openSection, setOpenSection] = useState("");
  const [selected, setSelected] = useState<OriginalityMatch>();
  const [rewording, setRewording] = useState<string>();
  const [reason, setReason] = useState("");
  const latest = useRef(project);
  latest.current = project;
  const { id } = project;
  const active = isActive(run);

  const load = useCallback(async () => {
    const [next, rows] = await Promise.all([originalityReport(id), originalityHistory(id).catch(() => [])]);
    setReport(next);
    setHistory(rows);
  }, [id]);

  useEffect(() => {
    if (!accountReady) return;
    let stopped = false;
    void Promise.all([load(), orchestraRuns(id)]).then(([, runs]) => {
      const last = followed(runs);
      if (last && !stopped) void orchestraRun(id, last.id).then(detail => { if (!stopped) setRun(detail); });
    }).catch(failure => { if (!stopped) setError(failure instanceof Error ? failure.message : "The originality report is unavailable."); });
    return () => { stopped = true; };
  }, [accountReady, id, load]);

  // Follow the revision while it runs; when it ends, adopt the saved manuscript and reload the report.
  useEffect(() => {
    if (!active || !run) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      try {
        const next = await orchestraRun(id, run!.id);
        if (stopped) return;
        setRun(next);
        if (!isActive(next)) {
          const saved = await getStudioProject(id);
          if (!stopped) adoptServerCopy(saved.project, saved.version);
          await load();
          return;
        }
      } catch (failure) {
        if (!stopped) setError(failure instanceof Error ? failure.message : "Progress is temporarily unavailable.");
      }
      if (!stopped) timer = window.setTimeout(poll, 2000);
    }
    timer = window.setTimeout(poll, 1200);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [active, run?.id, id, adoptServerCopy, load]); // eslint-disable-line react-hooks/exhaustive-deps

  async function act(name: string, work: () => Promise<void>) {
    setBusy(name);
    setError("");
    try { await work(); } catch (failure) { setError(failure instanceof Error ? failure.message : "This action could not be completed."); }
    finally { setBusy(""); }
  }

  const check = () => act("check", async () => {
    const version = await syncProject(latest.current);
    const next = await runOriginalityCheck(id, version);
    setReport(next);
    if (next.scientific?.recorded) {
      // The server recorded scientific issues in a new project version; adopt it so later saves do not conflict.
      const saved = await getStudioProject(id);
      adoptServerCopy(saved.project, saved.version);
    }
    setHistory(await originalityHistory(id).catch(() => []));
  });
  const revise = () => act("revise", async () => {
    const version = await syncProject(latest.current);
    setRun(await startOrchestra(id, { version, task: "originality_revision", instructions: "", venue: "article" }));
  });
  const decide = (match: OriginalityMatch, decision: "resolved" | "dismissed" | "open") => act("decide", async () => {
    if (!report?.id) return;
    const next = await decideMatch(id, report.id, match.id, decision, decision === "dismissed" ? reason.trim() : "");
    setReport(next);
    setSelected(next.matches?.find(row => row.id === match.id));
    setReason("");
  });

  /** The generated, cited statement that contains a match, if any: it can be reworded with its evidence link kept. */
  const statementFor = (match: OriginalityMatch) => {
    const body = project.sections.find(row => row.id === match.section_id)?.body ?? "";
    return project.claims.find(claim => {
      if (claim.sectionId !== match.section_id || claim.origin !== "generated" || !claim.hash || !claim.sourceId || !claim.text) return false;
      const start = body.indexOf(claim.text);
      return start >= 0 && match.start < start + claim.text.length && match.end > start;
    });
  };
  const reworded = () => act("reword", async () => {
    setRewording(undefined);
    setSelected(undefined);
    const next = await originalityReport(id);
    setReport(next);
    setHistory(await originalityHistory(id).catch(() => []));
  });

  const top = headline(report);
  const metrics = report?.metrics;
  const coverage = report?.coverage;
  const groups = matchesBySection(report);
  const unresolved = openMatches(report);
  const state = project.originality;
  const reviewOnly = report?.automatic_revision_enabled === false ||
    (report?.automatic_revision_enabled === undefined && state?.stopped === "automatic_revision_disabled");
  const maxAttempts = Number(report?.policy?.max_revision_attempts ?? 3);
  const timeline = attemptTimeline(run?.artifacts as { role: string; data: Record<string, unknown> }[] | undefined);
  const sections = project.sections.filter(section => groups.has(section.id) || metrics?.sections.some(row => row.section_id === section.id));

  return <section className="studio-panel studio-stack studio-originality" aria-labelledby="originality-title">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow">
        <h2 id="originality-title">Originality check</h2>
        <p className="studio-muted">Compares your manuscript with the sources CiteWise can read for this project. A screening aid, not a plagiarism verdict.</p>
      </div>
      <button type="button" className="studio-button secondary" disabled={!accountReady || active || Boolean(busy)} onClick={() => void check()}>
        {busy === "check" ? "Checking…" : report && report.status !== "not_checked" ? "Check again" : "Check originality"}</button>
      {report && OPEN_STATES.has(report.status) && !active && !reviewOnly && <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)}
        onClick={() => void revise()}>{busy === "revise" ? "Starting…" : "Revise automatically"}</button>}
      <button type="button" className="studio-button secondary" disabled={active} onClick={onFormat}>Continue to Format</button>
    </div>
    <label className="studio-check studio-originality-optin">
      <input type="checkbox" checked={Boolean(project.originalityPolicy?.external_discovery)} disabled={active || Boolean(busy)}
        onChange={event => update({ originalityPolicy: { ...(project.originalityPolicy ?? {}), external_discovery: event.target.checked } })} />
      <span>Also compare with open-access publications found by a topic search
        <small>Only the title and keywords are sent to the academic search services CiteWise already uses. Your manuscript text is never sent. Nothing is added to your sources.</small></span>
    </label>
    {error && <p role="alert" className="studio-note">{error}</p>}
    {active && run && <div className="studio-originality-progress" role="status" aria-live="polite">
      <span className="studio-spinner" aria-hidden="true" />
      <strong>{runLabel(run, project)}</strong>
      {typeof run.stage_attempts?.[run.cursor] === "number" && (run.stage_attempts?.[run.cursor] ?? 0) > 0 &&
        <small>Revision {run.stage_attempts?.[run.cursor]} of {maxAttempts}</small>}
      <button type="button" className="studio-button secondary" onClick={() => void act("cancel", async () => setRun(await performRunAction(id, run.id, "cancel")))}>Stop</button>
    </div>}
    {!active && run && run.status === "failed" && <p className="studio-note" role="status">The last revision stopped ({(run.reason ?? "unknown reason").replaceAll("_", " ")}). Completed sections and every earlier version were kept.</p>}
    {report?.outdated && <p className="studio-note" role="status">The manuscript changed after this report. Check again to update it.</p>}
    {state?.needsAuthor?.length ? <p className="studio-note" role="status">
      Review these sections. CiteWise could not safely revise their remaining matches automatically.{" "}
      {state.needsAuthor.map(sectionId => project.sections.find(row => row.id === sectionId)?.title).filter(Boolean).join(", ")}.</p> : null}
    {state?.restored?.length ? <p className="studio-note" role="status">
      The rewrite of {state.restored.map(sectionId => project.sections.find(row => row.id === sectionId)?.title).filter(Boolean).join(", ")} lost
      supported information, so the previous version was kept{state.status === "human_review_required" ? " for you to revise" : " and the section was revised again"}.</p> : null}
    {Object.entries(state?.literature ?? {}).some(([, row]) => row.needs_more_sources) && <div className="studio-note" role="status">
      <p>The literature review found fewer than two indexed sources for {Object.entries(state!.literature!).filter(([, row]) => row.needs_more_sources).length === 1 ? "one section" : "some sections"},
        so a synthesis across studies is limited. New sources need your approval before they are used.</p>
      <div className="studio-actions">{Object.entries(state!.literature!).filter(([, row]) => row.needs_more_sources).map(([sectionId]) =>
        <button key={sectionId} type="button" className="studio-button secondary" onClick={() => onWrite(sectionId)}>
          Find sources for {project.sections.find(row => row.id === sectionId)?.title ?? "this section"}</button>)}</div>
    </div>}
    {state?.stopped === "revision_limit" && <p className="studio-note" role="status">Automatic revision reached its limit of {maxAttempts} attempts. Review the remaining matches below.</p>}
    {state?.stopped === "no_safe_passages" && <p className="studio-note" role="status">No untried passage qualified for automatic revision. The remaining matches need your review.</p>}
    {reviewOnly && <p className="studio-note" role="status">Automatic revision is disabled. Review any flagged passages before final formatting.</p>}
    <ScientificReview project={project} accountReady={accountReady} syncProject={syncProject} adoptServerCopy={adoptServerCopy}
      aiCorrection={report?.ai_correction_enabled === true} />
    {state?.stopped === "revision_budget" && <p className="studio-note" role="status">Another automatic revision would exceed this project's model budget. Review the remaining matches below.</p>}

    <dl className="studio-originality-summary">
      <div><dt>Status</dt><dd><span className={`studio-originality-status is-${report?.status ?? "not_checked"}`}>{report?.status_label ?? "Not checked"}</span></dd></div>
      <div><dt>Textual similarity</dt><dd><strong>{top.value}</strong>{top.detail && <small>{top.detail}</small>}</dd></div>
      {metrics && <div><dt>Before exclusions</dt><dd><strong>{metrics.raw_similarity ?? 0}%</strong>
        <small>{similarityText(metrics.matched_words_raw, metrics.eligible_words, metrics.raw_similarity)}</small></dd></div>}
      <div><dt>Unresolved issues</dt><dd><strong>{report?.summary?.open_issues ?? 0}</strong>
        <small>{report?.summary ? `${report.summary.matches} matches, ${report.summary.attributed_matches} attributed` : ""}</small></dd></div>
      {coverage && <div><dt>Project sources compared</dt><dd><strong>{coverage.full_text_sources + coverage.abstract_only_sources} of {coverage.sources_total}</strong>
        <small>{coverage.full_text_sources} full text · {coverage.abstract_only_sources} abstract only · {coverage.unavailable_sources} unavailable</small></dd></div>}
      {coverage?.external && <div><dt>Open-access search</dt><dd><strong>{coverage.external.compared} compared</strong>
        <small>{coverage.external.discovered} discovered · {coverage.external.accessible} accessible · {coverage.external.unavailable.length} not accessible</small></dd></div>}
      {report?.attempt !== undefined && report.status !== "not_checked" && <div><dt>Revision</dt><dd><strong>{report.attempt}</strong><small>of up to {maxAttempts} automatic</small></dd></div>}
    </dl>

    {metrics && <details className="studio-advanced"><summary>How this is calculated</summary>
      <p>Similarity = {metrics.formula}. Eligible text: {metrics.eligible_definition}. Overlapping matches from several sources count once.
        "Textual similarity" leaves out properly quoted and attributed text, standard phrasing, mathematical expressions and matches dismissed with a reason.
        Similar-meaning indicators come from the local embedding model and are never counted in the percentage.</p>
      <p>{report?.policy?.label} Review triggers: {report?.policy?.overall_threshold}% overall or {report?.policy?.section_threshold}% in one section,
        and any substantial uncited copied passage regardless of the percentage. The check made {report?.model_calls ?? 0} model calls.</p>
    </details>}

    {sections.length > 0 && <div className="studio-originality-sections" role="list" aria-label="Sections">
      {sections.map(section => {
        const rows = groups.get(section.id) ?? [];
        const metric = metrics?.sections.find(row => row.section_id === section.id);
        const issues = rows.filter(row => row.review === "open" && !row.permitted).length;
        const expanded = openSection === section.id;
        return <div role="listitem" key={section.id} className={`studio-originality-section${issues ? " has-issues" : ""}`}>
          <button type="button" className="studio-originality-row" aria-expanded={expanded} onClick={() => { setOpenSection(expanded ? "" : section.id); setSelected(undefined); }}>
            <span className="studio-grow">{section.title}</span>
            <small>{metric?.eligible ? `${metric.adjusted_similarity ?? 0}%` : "Not scored"}</small>
            <small>{issues ? `${issues} to review` : rows.length ? "No open issues" : "No matches"}</small>
          </button>
          {expanded && <div className="studio-originality-detail">
            <p className="studio-originality-text">{highlightSegments(section.body, rows).map((segment, index) =>
              segment.match ? <mark key={index} className={`severity-${segment.match.severity}${segment.match.permitted ? " is-permitted" : ""}${segment.match.review !== "open" ? " is-reviewed" : ""}${selected?.id === segment.match.id ? " is-selected" : ""}`}
                tabIndex={0} role="button" aria-label={`${segment.match.category_label}: ${segment.match.source.title}`}
                onClick={() => setSelected(segment.match)} onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setSelected(segment.match); } }}>
                {segment.text}</mark> : <span key={index}>{segment.text}</span>)}</p>
            {selected && selected.section_id === section.id ? <article className="studio-originality-compare" aria-label="Side-by-side comparison">
              <div><h4>Your manuscript</h4><blockquote>{selected.text}</blockquote></div>
              <div><h4>{selected.source.kind === "section" ? `Earlier section: ${selected.source.title}` : selected.source.title || "Source"}</h4>
                <blockquote>{selected.source.excerpt.before}<mark>{selected.source.excerpt.matched}</mark>{selected.source.excerpt.after}</blockquote>
                <small className="studio-originality-meta">{selected.source.page ? <span>Page {selected.source.page}</span> : null}
                  {selected.source.kind === "abstract" ? <span>Abstract</span> : null}
                  {selected.source.url ? <a href={selected.source.url} target="_blank" rel="noreferrer">{selected.source.doi ? `doi:${selected.source.doi}` : "Original source"}</a> : null}</small></div>
              <div className="studio-originality-compare-foot">
                <p><strong>{selected.category_label}</strong> · {METHOD_LABELS[selected.method]} · {severityLabel[selected.severity]} severity · {selected.words} words
                  {selected.attributed ? " · cited" : " · not cited"}</p>
                <p>{selected.action}</p>
                {selected.review !== "open" ? <p className="studio-muted">{selected.review === "dismissed" ? `Dismissed: ${selected.review_reason}` : "Marked resolved."}{" "}
                  <button type="button" className="studio-link" onClick={() => void decide(selected, "open")}>Reopen</button></p>
                  : !selected.permitted && <div className="studio-actions">
                    {statementFor(selected) && <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy)}
                      onClick={() => setRewording(selected.id)}>Reword this statement</button>}
                    <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => onWrite(section.id)}>Edit section</button>
                    <button type="button" className="studio-button secondary" disabled={Boolean(busy)} onClick={() => void decide(selected, "resolved")}>Mark resolved</button>
                    <input aria-label="Reason for dismissing" placeholder="Reason, for example licensed text" maxLength={500} value={reason} onChange={event => setReason(event.target.value)} />
                    <button type="button" className="studio-button secondary" disabled={Boolean(busy) || reason.trim().length < 3} onClick={() => void decide(selected, "dismissed")}>Dismiss</button>
                  </div>}
                {rewording === selected.id && (() => {
                  const claim = statementFor(selected)!;
                  return <ClaimCorrection project={project} target={{ kind: "claims", id: claim.id }}
                    claim={{ id: claim.id, hash: claim.hash!, text: claim.text, sourceId: claim.sourceId }}
                    passages={claim.passageId && claim.passage ? [{ passage_id: claim.passageId, source_id: claim.sourceId,
                      locator: claim.locator ?? "", quote: claim.passage }] : []}
                    accountReady={accountReady} syncProject={syncProject} adoptServerCopy={adoptServerCopy}
                    onApplied={() => void reworded()} onCancel={() => setRewording(undefined)} />;
                })()}
              </div>
            </article> : rows.length > 0 && <p className="studio-muted">Select highlighted text to compare it with the source.</p>}
          </div>}
        </div>;
      })}
    </div>}
    {report && report.status === "no_unresolved_issues" && unresolved.length === 0 && <p className="studio-muted">No unresolved issues were detected under the selected policy. This does not guarantee originality: only the sources listed below were compared.</p>}

    {coverage && <details className="studio-advanced"><summary>Comparison sources</summary>
      <p className="studio-muted">{coverage.scope}</p>
      <ul className="studio-originality-sources">
        {coverage.available.map(row => <li key={"a" + row.title}><span>{row.title}</span><small>{row.basis}</small></li>)}
        {coverage.abstract_only.map(row => <li key={"b" + row.title}><span>{row.title}</span><small>Abstract only</small></li>)}
        {coverage.unavailable.map(row => <li key={"c" + row.title}><span>{row.title}</span><small>Not compared: {row.reason}</small></li>)}
        {coverage.external?.compared_sources.map(row => <li key={"e" + row.title}><span>{row.title}</span><small>Open-access search · full text</small></li>)}
        {coverage.external?.unavailable.map(row => <li key={"f" + row.title}><span>{row.title}</span><small>Open-access search · not accessible ({row.reason.replaceAll("_", " ")})</small></li>)}
      </ul>
      <p className="studio-muted">Coverage is limited to these publications. This is not a comprehensive plagiarism database check.</p>
    </details>}
    {timeline.length > 1 && <section className="studio-originality-timeline" aria-label="Automatic revision">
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
    </section>}
    {history.length > 1 && <details className="studio-advanced"><summary>Revision history ({history.length})</summary>
      <table className="studio-confidence-table"><thead><tr><th scope="col">Checked</th><th scope="col">Revision</th><th scope="col">Status</th>
        <th scope="col">Similarity</th><th scope="col">Open issues</th></tr></thead>
        <tbody>{history.map(row => <tr key={row.id}><td>{new Date(row.created).toLocaleString()}</td><td>{row.attempt}</td>
          <td>{row.status.replaceAll("_", " ")}</td><td>{row.adjusted_similarity ?? "n/a"}{row.adjusted_similarity !== null ? "%" : ""}</td><td>{row.open_issues ?? 0}</td></tr>)}</tbody></table>
      <p className="studio-muted">Every earlier manuscript version is kept in Versions (Write, Research tools).</p>
    </details>}
  </section>;
}
