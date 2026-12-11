import { serverTime } from "../utils/serverTime";
import { useCallback, useEffect, useRef, useState } from "react";
import { countWords, type Project } from "./model";
import { orchestraRun, orchestraRuns, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { decideMatch, downloadOriginalityReport, originalityHistory, originalityReport, runOriginalityCheck, type ReportHistoryRow } from "./originalityApi";
import { attemptTimeline, headline, highlightSegments, matchesBySection, METHOD_LABELS, OPEN_STATES, openMatches,
  originalityStageLabel, type OriginalityMatch, type OriginalityReport } from "./originality";
import { isActive } from "./runSync";
import ClaimCorrection from "./ClaimCorrection";
import OriginalityTimeline from "./OriginalityTimeline";
import ScientificReview from "./ScientificReview";
import SectionRewrite from "./SectionRewrite";
import SectionWorkspace from "./SectionWorkspace";
import { openScientificIssues } from "./scientificIssues";
import { matchExplanation, needsReview, reviewOrder, statusTone } from "./sectionEditing";
import { getStudioProject } from "./studioApi";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onWrite: (sectionId?: string) => void; onReview: () => void;
};
type View = "overview" | "matches" | "scientific";
type Filter = "all" | "review" | "eligible";

const ORIGINALITY_ROLES = new Set(["originality_check", "originality_literature", "originality_outline"]);
const number = new Intl.NumberFormat();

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

export default function OriginalityStage({ project, update, accountReady, syncProject, adoptServerCopy, onWrite, onReview }: Props) {
  const [report, setReport] = useState<OriginalityReport>();
  const [loaded, setLoaded] = useState(false);
  const [history, setHistory] = useState<ReportHistoryRow[]>([]);
  const [run, setRun] = useState<OrchestraRun>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [view, setView] = useState<View>("overview");
  const [filter, setFilter] = useState<Filter>("all");
  const [workspace, setWorkspace] = useState("");
  const [openSection, setOpenSection] = useState("");
  const [selected, setSelected] = useState<OriginalityMatch>();
  const [rewording, setRewording] = useState<string>();
  const [rewriting, setRewriting] = useState<string>();
  const latest = useRef(project);
  latest.current = project;
  const { id } = project;
  const active = isActive(run);

  const load = useCallback(async () => {
    const [next, rows] = await Promise.all([originalityReport(id), originalityHistory(id).catch(() => [])]);
    setReport(next);
    setHistory(rows);
    setLoaded(true);
  }, [id]);

  useEffect(() => {
    if (!accountReady) return;
    let stopped = false;
    void Promise.all([load(), orchestraRuns(id)]).then(([, runs]) => {
      const last = followed(runs);
      if (last && !stopped) void orchestraRun(id, last.id).then(detail => { if (!stopped) setRun(detail); });
    }).catch(failure => { if (!stopped) { setLoaded(true); setError(failure instanceof Error ? failure.message : "The plagiarism report is unavailable."); } });
    return () => { stopped = true; };
  }, [accountReady, id, load]);

  // Follow a revision while it runs; when it ends, adopt the saved manuscript and reload the report.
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

  async function act<T>(name: string, work: () => Promise<T>): Promise<T | undefined> {
    setBusy(name);
    setError("");
    try { return await work(); } catch (failure) {
      setError(failure instanceof Error ? failure.message : "This action could not be completed.");
      return undefined;
    } finally { setBusy(""); }
  }

  /** Save the given manuscript, check it, and adopt any scientific issues the server recorded. */
  async function checkProject(next: Project) {
    const version = await syncProject(next);
    const fresh = await runOriginalityCheck(id, version);
    setReport(fresh);
    if (fresh.scientific?.recorded) {
      const saved = await getStudioProject(id);
      adoptServerCopy(saved.project, saved.version);
    }
    setHistory(await originalityHistory(id).catch(() => []));
    return fresh;
  }
  const check = () => act("check", () => checkProject(latest.current));
  const recheckSection = (edited: Project) => {
    update(edited);
    latest.current = edited;
    return act("check", () => checkProject(edited)).then(result => {
      if (!result) throw new Error("The manuscript could not be rechecked. Your changes are kept as a draft.");
      return result;
    });
  };
  const revise = () => act("revise", async () => {
    const version = await syncProject(latest.current);
    setRun(await startOrchestra(id, { version, task: "originality_revision", instructions: "", venue: "article" }));
  });
  const decide = (match: OriginalityMatch, decision: "resolved" | "dismissed" | "open", reason = "") => act("decide", async () => {
    if (!report?.id) return;
    const next = await decideMatch(id, report.id, match.id, decision, decision === "dismissed" ? reason : "");
    setReport(next);
    setSelected(next.matches?.find(row => row.id === match.id));
  }).then(() => undefined);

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
    await load();
  });

  const checked = Boolean(report && report.status !== "not_checked");
  const top = headline(report);
  const metrics = report?.metrics;
  const coverage = report?.coverage;
  const groups = matchesBySection(report);
  const unresolved = openMatches(report);
  const scientificOpen = openScientificIssues(project).length;
  const reviewRows = report?.section_review ?? [];
  const ordered = reviewOrder(reviewRows);
  const shown = ordered.filter(row => filter === "all" || (filter === "review" ? needsReview(row) : row.status === "eligible"));
  const eligibleCount = reviewRows.filter(row => row.status === "eligible").length;
  const reviewCount = reviewRows.filter(needsReview).length;
  const state = project.originality;
  const reviewOnly = report?.automatic_revision_enabled === false ||
    (report?.automatic_revision_enabled === undefined && state?.stopped === "automatic_revision_disabled");
  const maxAttempts = Number(report?.policy?.max_revision_attempts ?? 3);
  const timeline = attemptTimeline(run?.artifacts as { role: string; data: Record<string, unknown> }[] | undefined);
  const words = project.sections.reduce((sum, section) => sum + countWords(section.body), 0);
  const approvedSources = project.candidates.filter(source => project.approved.includes(source.id));
  const external = Boolean(project.originalityPolicy?.external_discovery);
  const action = report?.next_action;
  const matchSections = project.sections.filter(section => groups.has(section.id));

  const externalOption = <label className="studio-check studio-originality-optin">
    <input type="checkbox" checked={external} disabled={active || Boolean(busy)}
      onChange={event => update({ originalityPolicy: { ...(project.originalityPolicy ?? {}), external_discovery: event.target.checked } })} />
    <span>Also compare with open-access publications found by a topic search
      <small>Only your title and keywords are sent to the academic search services CiteWise already uses. Your manuscript text is never
        sent, and nothing is added to your sources.</small></span>
  </label>;

  const progress = busy === "check" && <div className="studio-originality-progress" role="status" aria-live="polite">
    <span className="studio-spinner" aria-hidden="true" />
    <strong>Comparing your manuscript with {approvedSources.length} approved source{approvedSources.length === 1 ? "" : "s"}
      {external ? " and open-access publications" : ""}…</strong>
  </div>;

  if (workspace) {
    return <section className="studio-panel studio-stack studio-originality" aria-label="Plagiarism & Originality">
      {error && <p role="alert" className="studio-note">{error}</p>}
      {progress}
      <SectionWorkspace project={project} sectionId={workspace} report={report} accountReady={accountReady} busy={busy === "check" || busy === "decide"}
        update={update} recheck={recheckSection} decide={decide}
        onScientific={() => { setWorkspace(""); setView("scientific"); }} onClose={() => setWorkspace("")} />
    </section>;
  }

  return <section className="studio-panel studio-stack studio-originality" aria-labelledby="originality-title">
    <div className="studio-actions studio-stage-header">
      <div className="studio-grow">
        <h2 id="originality-title">Plagiarism &amp; Originality</h2>
        <p className="studio-muted">Find text that matches your sources, statements that do not match their citations, and what to fix before formatting.</p>
      </div>
      {checked && <button type="button" className="studio-button secondary" disabled={!accountReady || active || Boolean(busy)} onClick={() => void check()}>
        {busy === "check" ? "Checking…" : "Check again"}</button>}
      {checked && report && OPEN_STATES.has(report.status) && !active && !reviewOnly && <button type="button" className="studio-button secondary"
        disabled={!accountReady || Boolean(busy)} onClick={() => void revise()}>{busy === "revise" ? "Starting…" : "Revise automatically"}</button>}
      {checked && <button type="button" className="studio-button secondary" disabled={Boolean(busy)}
        onClick={() => void act("download", () => downloadOriginalityReport(id))}>{busy === "download" ? "Preparing…" : "Download report (Markdown)"}</button>}
      {checked && <button type="button" className="studio-button secondary" disabled={Boolean(busy)}
        onClick={() => void act("download-pdf", () => downloadOriginalityReport(id, "pdf"))}>
        {busy === "download-pdf" ? "Preparing PDF…" : "Download report (PDF)"}</button>}
      {checked && <button type="button" className={action?.code === "format" ? "studio-button" : "studio-button secondary"} disabled={active}
        onClick={onReview}>Continue to Review &amp; Export</button>}
    </div>
    {error && <p role="alert" className="studio-note">{error}</p>}
    {progress}
    {active && run && <div className="studio-originality-progress" role="status" aria-live="polite">
      <span className="studio-spinner" aria-hidden="true" />
      <strong>{runLabel(run, project)}</strong>
      {typeof run.stage_attempts?.[run.cursor] === "number" && (run.stage_attempts?.[run.cursor] ?? 0) > 0 &&
        <small>Revision {run.stage_attempts?.[run.cursor]} of {maxAttempts}</small>}
      <button type="button" className="studio-button secondary" onClick={() => void act("cancel", async () => setRun(await performRunAction(id, run.id, "cancel")))}>Stop</button>
    </div>}
    {!active && run && run.status === "failed" && <p className="studio-note" role="status">The last automatic revision stopped. Completed sections and every earlier version were kept.</p>}

    {loaded && !checked && !active && busy !== "check" && <div className="studio-plagiarism-start">
      <h3>Check your manuscript for plagiarism</h3>
      <p>CiteWise compares your text with the full text of your project's sources and highlights passages that match closely,
        whether or not they are cited. A match is a prompt to rewrite, quote or cite, not a verdict.</p>
      <dl className="studio-plagiarism-facts">
        <div><dt>Manuscript</dt><dd>{project.title || project.topic || "Untitled manuscript"}</dd></div>
        <div><dt>Length</dt><dd>{number.format(words)} words in {project.sections.length} sections</dd></div>
        <div><dt>Sources to compare</dt><dd>{approvedSources.length} approved project source{approvedSources.length === 1 ? "" : "s"}</dd></div>
      </dl>
      {externalOption}
      <div className="studio-actions">
        <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy) || !words} onClick={() => void check()}>Check plagiarism</button>
        {!words && <span className="studio-muted">Write your manuscript first.</span>}
      </div>
    </div>}

    {checked && report && <>
      {report.outdated && <p className="studio-note" role="status">Your manuscript changed after this check. Check again to update the results.</p>}
      <div role="tablist" aria-label="Report views" className="studio-tabs">
        {([["overview", "Overview", null], ["matches", "Matching content", unresolved.length], ["scientific", "Scientific review", scientificOpen]] as const)
          .map(([key, label, count]) => <button key={key} role="tab" type="button" id={`originality-tab-${key}`} aria-selected={view === key}
            aria-controls={`originality-panel-${key}`} tabIndex={view === key ? 0 : -1} className="studio-tab"
            onClick={() => setView(key)}
            onKeyDown={event => {
              const order: View[] = ["overview", "matches", "scientific"];
              const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
              if (!step) return;
              event.preventDefault();
              const next = order[(order.indexOf(view) + step + order.length) % order.length];
              setView(next);
              document.getElementById(`originality-tab-${next}`)?.focus();
            }}>
            {label}{count ? <span className="studio-tab-count">{count}</span> : null}</button>)}
      </div>

      {view === "overview" && <div role="tabpanel" id="originality-panel-overview" aria-labelledby="originality-tab-overview" className="studio-stack">
        <div className="studio-plagiarism-hero">
          <div className="studio-plagiarism-score">
            <span className="studio-plagiarism-figure">{top.value}</span>
            <span className="studio-muted">Textual similarity{metrics ? ` · ${number.format(metrics.matched_words_adjusted)} of ${number.format(metrics.eligible_words)} words match sources` : ""}</span>
            <span className={`studio-originality-status is-${report.status}`}>{report.status_label}</span>
            {report.status === "no_unresolved_issues" && <span className="studio-muted">No unresolved issues under the selected policy. This is not proof that the text is original.</span>}
          </div>
          <dl className="studio-plagiarism-stats">
            <div><dt>Unresolved matches</dt><dd>{report.summary?.open_issues ?? 0}</dd></div>
            <div><dt>Cited matches</dt><dd>{report.summary?.attributed_matches ?? 0}</dd></div>
            <div><dt>Scientific issues</dt><dd>{scientificOpen}</dd></div>
            <div><dt>Sources compared</dt><dd>{coverage ? `${coverage.full_text_sources + coverage.abstract_only_sources} of ${coverage.sources_total}` : "–"}</dd></div>
            <div><dt>Full text available</dt><dd>{coverage ? `${coverage.full_text_sources} of ${coverage.sources_total}` : "–"}</dd></div>
            <div><dt>Sections ready</dt><dd>{eligibleCount} of {reviewRows.length}</dd></div>
            <div><dt>Need review</dt><dd>{reviewCount}</dd></div>
          </dl>
        </div>
        <p className="studio-muted">Similarity is a screening result based only on the sources listed under Details. It is not a definitive plagiarism
          verdict and not a search of the whole internet.</p>
        {action && <div className={`studio-next-action is-${action.code}`} role="status">
          <p><strong>Next step:</strong> {action.message}</p>
          {action.code === "review_section" && action.section_id &&
            <button type="button" className="studio-button" onClick={() => setWorkspace(action.section_id!)}>Review section</button>}
          {action.code === "recheck" && <button type="button" className="studio-button" disabled={!accountReady || Boolean(busy) || active}
            onClick={() => void check()}>Check again</button>}
          {action.code === "sources" && <button type="button" className="studio-button secondary" onClick={() => onWrite()}>Manage sources</button>}
        </div>}
        {reviewCount > 0 && (Boolean(state?.needsAuthor?.length) || reviewOnly) && <p className="studio-muted">
          {reviewOnly ? "Automatic revision is turned off, so you revise flagged passages yourself. " : ""}
          {state?.needsAuthor?.length ? "Automatic revision handed some passages to you because it could not revise them safely." : ""}</p>}

        <section aria-labelledby="section-review-title" className="studio-stack">
          <div className="studio-actions">
            <h3 id="section-review-title" className="studio-grow">Sections</h3>
            <div role="group" aria-label="Filter sections" className="studio-segmented">
              {([["all", `All (${reviewRows.length})`], ["review", `Need review (${reviewCount})`], ["eligible", `Ready (${eligibleCount})`]] as const)
                .map(([key, label]) => <button key={key} type="button" aria-pressed={filter === key} onClick={() => setFilter(key)}>{label}</button>)}
            </div>
          </div>
          {shown.length === 0 ? <p className="studio-muted">{filter === "review" ? "No section needs review." : "No sections to show."}</p>
            : <ul className="studio-section-review" aria-label="Section review">
              {shown.map(row => <li key={row.section_id} className={`is-${statusTone(row.status)}`}>
                <div className="studio-section-review-main">
                  <strong>{row.title}</strong>
                  <span className={`studio-review-chip is-${statusTone(row.status)}`}>{row.label}</span>
                  <p className="studio-muted">{row.reason}</p>
                </div>
                <dl className="studio-section-review-figures">
                  <div><dt>Similarity</dt><dd>{typeof row.similarity === "number" ? `${row.similarity}%` : "Not scored"}</dd></div>
                  <div><dt>Issues</dt><dd>{row.open_matches + row.scientific_issues}</dd></div>
                </dl>
                <button type="button" className={needsReview(row) ? "studio-button" : "studio-button secondary"}
                  aria-label={`${needsReview(row) ? "Review" : "Edit"} ${row.title}`}
                  onClick={() => setWorkspace(row.section_id)}>{needsReview(row) ? "Review" : "Edit section"}</button>
              </li>)}
            </ul>}
        </section>

        <details className="studio-advanced"><summary>Details</summary>
          {metrics && <>
            <p>Similarity = {metrics.formula}. Eligible text: {metrics.eligible_definition}. Overlapping matches from several sources count once.</p>
            <p>Before exclusions: {metrics.raw_similarity ?? 0}% ({number.format(metrics.matched_words_raw)} of {number.format(metrics.eligible_words)} words).
              After exclusions: {metrics.adjusted_similarity ?? 0}%. Exclusions are properly quoted and attributed text, standard phrasing,
              mathematical expressions and matches dismissed with a reason. Similar-meaning indicators are never counted.</p>
          </>}
          <p>{report.policy?.label} A section needs review at {report.policy?.section_threshold}% in that section or {report.policy?.overall_threshold}% overall,
            and whenever a substantial copied passage is not cited. This check made {report.model_calls ?? 0} AI model calls.</p>
          {coverage && <>
            <h4>Sources compared</h4>
            <p className="studio-muted">{coverage.scope}</p>
            <ul className="studio-originality-sources">
              {coverage.available.map(row => <li key={"a" + row.title}><span>{row.title}</span><small>Full text · {row.basis}</small></li>)}
              {coverage.abstract_only.map(row => <li key={"b" + row.title}><span>{row.title}</span><small>Abstract only</small></li>)}
              {coverage.unavailable.map(row => <li key={"c" + row.title}><span>{row.title}</span><small>Not compared: {row.reason}</small></li>)}
              {coverage.external?.compared_sources.map(row => <li key={"e" + row.title}><span>{row.title}</span><small>Additional open-access publication · full text</small></li>)}
              {coverage.external?.unavailable.map(row => <li key={"f" + row.title}><span>{row.title}</span><small>Found by topic search but not accessible</small></li>)}
            </ul>
            {coverage.unavailable.length > 0 && <p className="studio-muted">Sources without readable text could not be compared. Approve full-text versions
              in Research to widen the comparison. New sources are never approved automatically.</p>}
          </>}
          {externalOption}
          {history.length > 1 && <>
            <h4>Check history</h4>
            <table className="studio-confidence-table"><thead><tr><th scope="col">Checked</th><th scope="col">Status</th>
              <th scope="col">Similarity</th><th scope="col">Open issues</th></tr></thead>
              <tbody>{history.map(row => <tr key={row.id}><td>{new Date(serverTime(row.created)).toLocaleString()}</td>
                <td>{row.status.replaceAll("_", " ")}</td><td>{row.adjusted_similarity ?? "n/a"}{row.adjusted_similarity !== null ? "%" : ""}</td>
                <td>{row.open_issues ?? 0}</td></tr>)}</tbody></table>
          </>}
          {timeline.length > 1 && <OriginalityTimeline timeline={timeline} project={project} run={run} onWrite={onWrite} />}
        </details>
      </div>}

      {view === "matches" && <div role="tabpanel" id="originality-panel-matches" aria-labelledby="originality-tab-matches" className="studio-stack">
        {matchSections.length === 0 ? <p className="studio-muted">No matching text was found in the compared sources.</p>
          : <div className="studio-originality-sections" role="list" aria-label="Sections with matching text">
            {matchSections.map(section => {
              const rows = groups.get(section.id) ?? [];
              const issues = rows.filter(row => row.review === "open" && !row.permitted).length;
              const expanded = openSection === section.id;
              return <div role="listitem" key={section.id} className={`studio-originality-section${issues ? " has-issues" : ""}`}>
                <button type="button" className="studio-originality-row" aria-expanded={expanded}
                  onClick={() => { setOpenSection(expanded ? "" : section.id); setSelected(undefined); }}>
                  <span className="studio-grow">{section.title}</span>
                  <small>{issues ? `${issues} to review` : "No open matches"}</small>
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
                        {selected.source.section ? <span>{selected.source.section}</span> : null}
                        {selected.source.kind === "abstract" ? <span>Abstract</span> : null}
                        {selected.source.url ? <a href={selected.source.url} target="_blank" rel="noreferrer">{selected.source.doi ? `doi:${selected.source.doi}` : "Original source"}</a> : null}</small></div>
                    <div className="studio-originality-compare-foot">
                      <p><strong>{selected.category_label}</strong> · {METHOD_LABELS[selected.method]} · {selected.words} words · {selected.attributed ? "cited" : "not cited"}</p>
                      <p>{matchExplanation(selected)}</p>
                      {selected.review !== "open" ? <p className="studio-muted">{selected.review === "dismissed" ? `Dismissed: ${selected.review_reason}` : "Marked resolved."}{" "}
                        <button type="button" className="studio-link" onClick={() => void decide(selected, "open")}>Reopen</button></p>
                        : !selected.permitted && <div className="studio-actions">
                          <button type="button" className="studio-button" onClick={() => setWorkspace(section.id)}>Edit in section editor</button>
                          {statementFor(selected) && <button type="button" className="studio-button secondary" disabled={!accountReady || Boolean(busy)}
                            onClick={() => setRewording(selected.id)}>Reword this statement</button>}
                          {report.rewrite_proposals_enabled && statementFor(selected) && rewriting !== selected.id &&
                            <button type="button" className="studio-button secondary" disabled={!accountReady || Boolean(busy)}
                              onClick={() => { setRewording(undefined); setRewriting(selected.id); }}>Suggest a rewrite</button>}
                        </div>}
                      {rewriting === selected.id && <SectionRewrite project={project} sectionId={section.id} accountReady={accountReady}
                        syncProject={syncProject} adoptServerCopy={adoptServerCopy} onEdit={() => { setRewriting(undefined); setWorkspace(section.id); }}
                        onClose={() => setRewriting(undefined)}
                        onApplied={() => void act("rewrite", async () => { setRewriting(undefined); setSelected(undefined); await load(); })} />}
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
      </div>}

      {view === "scientific" && <div role="tabpanel" id="originality-panel-scientific" aria-labelledby="originality-tab-scientific" className="studio-stack">
        {scientificOpen === 0 && !(project.corrections ?? []).length
          ? <p className="studio-muted">No statements were flagged against their cited sources in this check.</p>
          : <ScientificReview project={project} accountReady={accountReady} syncProject={syncProject} adoptServerCopy={adoptServerCopy}
            aiCorrection={report.ai_correction_enabled === true} />}
      </div>}
    </>}
  </section>;
}
