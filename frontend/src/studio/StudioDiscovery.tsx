import { useEffect, useMemo, useRef, useState } from "react";
import { observedFetch } from "../services/telemetry";
import { ACCESSIBLE, accessLabel, approveSource, discoveryInputs, recommendationSource, sameSource, type Discovery, type Recommendation } from "./academicDiscovery";
import { safeUrl, studioLog, type Project } from "./model";
import { SourceCard, SourceWorkspace } from "./StudioSources";
import LiteratureMatrix, { PaperActions } from "./LiteratureMatrix";
import type { Paper } from "../services/papersApi";

const api = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");
const inFlight = new Map<string, Promise<Discovery>>();
const providerNames: Record<string, string> = { crossref: "Crossref", openalex: "OpenAlex", library: "CiteWise Library" };

function fetchDiscovery(operation: string, inputs: string, page: number, request: string) {
  const key = JSON.stringify([operation, inputs, page]);
  const pending = inFlight.get(key);
  if (pending) return pending;
  const next = observedFetch("studio", `${api}/api/v1/discovery/studio`, {
    method: "POST", credentials: "include",
    headers: { "Content-Type": "application/json", "X-Operation-ID": operation },
    body: JSON.stringify({ ...JSON.parse(inputs), page }),
  }, request).then(async response => {
    if (!response.ok) {
      if (response.status === 401) throw new Error("Your session has expired. Sign in to run discovery.");
      if (response.status === 422) throw new Error("Use a searchable topic and keep each planner entry within its length limit.");
      if (response.status === 429) throw new Error("Academic discovery is rate limited. Try again later.");
      throw new Error("The CiteWise discovery endpoint could not complete the request.");
    }
    const payload: Discovery = await response.json();
    if (!Array.isArray(payload?.results) || !payload.provider_errors ||
        !payload.results.every(item => item && typeof item.id === "string" && typeof item.title === "string" &&
          typeof item.status === "string" && Array.isArray(item.authors) && Array.isArray(item.sources) &&
          Array.isArray(item.categories) && Array.isArray(item.matches) && Array.isArray(item.methods))) {
      throw new Error("CiteWise returned an invalid discovery response.");
    }
    return payload;
  }).finally(() => { inFlight.delete(key); });
  inFlight.set(key, next);
  return next;
}

function categories(record: Recommendation) {
  return record.categories.length ? record.categories : ["Topic match"];
}

export default function StudioDiscovery({ project, update, papers }: {
  project: Project; update: (patch: Partial<Project>) => void; papers: Paper[];
}) {
  const [input, setInput] = useState(() => JSON.stringify(discoveryInputs(project)));
  const [page, setPage] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const [results, setResults] = useState<Recommendation[]>([]);
  const [response, setResponse] = useState<Discovery>();
  const [error, setError] = useState("");
  // A written project reopens with its chosen sources as saved; academic providers are searched again only when the
  // author asks (measured: every reopen otherwise sent three OpenAlex and Crossref requests). Projects still being
  // set up keep searching automatically.
  const [requested, setRequested] = useState(() => !(project.approved.length > 0 && project.sections.some(section => section.body.trim())));
  const [busy, setBusy] = useState(requested);
  const [shown, setShown] = useState(8);
  const [filter, setFilter] = useState("All papers");
  const [sort, setSort] = useState("Relevance");
  const [hideRejected, setHideRejected] = useState(true);
  const [view, setView] = useState<"discover" | "matrix">("discover");
  const [selectedId, setSelectedId] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const inspector = useRef<HTMLElement>(null);
  const opener = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!requested) return;
    let active = true;
    const request = crypto.randomUUID();
    setBusy(true);
    setError("");
    studioLog("RESEARCH DISCOVERY STARTED", "started", project.id, request);
    void fetchDiscovery(project.id, input, page, request).then(data => {
      if (!active) return;
      setResponse(data);
      setResults(previous => {
        const records = page === 1 ? [] : [...previous];
        for (const record of data.results) {
          if (!records.some(item => item.id === record.id || sameSource(recommendationSource(item), recommendationSource(record)))) records.push(record);
        }
        return records;
      });
      setBusy(false);
    }).catch(failure => {
      if (!active) return;
      setError(failure instanceof Error && !(failure instanceof TypeError) ? failure.message : "The discovery service could not be reached. Check your connection and try again.");
      studioLog("API RESPONSE", "failed", project.id, request);
      setBusy(false);
    });
    return () => { active = false; };
  }, [input, project.id, page, attempt, requested]);

  const filtered = useMemo(() => results.filter(record => {
    const source = recommendationSource(record);
    return (!hideRejected || !project.rejectedSources?.includes(source.id)) &&
      (filter === "All papers" || (filter === "Open access" ? Boolean(record.pdf_url) : categories(record).includes(filter)));
  }).sort((first, second) => sort === "Newest" ? (second.year ?? 0) - (first.year ?? 0) :
    sort === "Oldest" ? (first.year ?? 9999) - (second.year ?? 9999) : second.score - first.score),
  [filter, hideRejected, project.rejectedSources, results, sort]);

  const visible = Math.min(shown, filtered.length);
  useEffect(() => {
    if (response) studioLog("FRONTEND RENDER", error ? "failed" : "rendered", project.id, response.request_id, {
      visible, dispatches: response.dispatch_count,
    });
  }, [error, project.id, response, visible]);

  function removeReference(record: Recommendation) {
    const source = recommendationSource(record);
    const existing = project.candidates.find(item => sameSource(item, source));
    update({
      rejectedSources: [...new Set([...(project.rejectedSources ?? []), source.id])],
      approved: project.approved.filter(id => id !== existing?.id),
      claims: project.claims.map(claim => claim.sourceId === existing?.id ? { ...claim, status: "Not checked" } : claim),
    });
    studioLog("REFERENCE APPROVAL", "removed", project.id, response?.request_id);
  }

  function searchAgain() {
    setResults([]);
    setResponse(undefined);
    setShown(8);
    setPage(1);
    setSelectedId("");
    setChecked([]);
    setInput(JSON.stringify(discoveryInputs(project)));
    setRequested(true);
    setAttempt(value => value + 1);
  }

  function approveSelected(selectedRecords: Recommendation[]) {
    let next = project;
    for (const record of selectedRecords) next = { ...next, ...approveSource(next, recommendationSource(record)) };
    if (selectedRecords.length) {
      update({ candidates: next.candidates, approved: next.approved, rejectedSources: next.rejectedSources });
      studioLog("REFERENCE APPROVAL", "approved", project.id, response?.request_id, { count: selectedRecords.length });
    }
    setChecked([]);
  }

  // Recommend only sources whose full text can be retrieved: a DOI alone does not provide evidence.
  const available = filtered.filter(record => {
    const candidate = recommendationSource(record);
    return !project.rejectedSources?.includes(candidate.id) && !["retracted", "withdrawn", "conflicting"].includes(record.status) &&
      ACCESSIBLE.has(record.access ?? (candidate.paperId ? "library" : "")) &&
      !project.candidates.some(source => project.approved.includes(source.id) && sameSource(source, candidate));
  }).sort((first, second) => second.score - first.score);
  const unavailableApproved = project.candidates.filter(source => project.approved.includes(source.id) &&
    ["full_text_unavailable", "processing_failed"].includes(source.fullTextStatus ?? ""));
  const indexedApproved = project.candidates.filter(source => project.approved.includes(source.id) &&
    (source.fullTextStatus === "evidence_indexed" || source.paperId)).length;
  const recommended = available.slice(0, Math.max(0, 6 - indexedApproved));
  const alternatives = unavailableApproved.length ? available.slice(0, unavailableApproved.length) : [];
  // Sources whose full text could not be retrieved are replaced automatically, once each, by the best-ranked
  // accessible alternatives. The author can still remove any of them; at most eight replacements are made.
  const replaced = project.replacedSources ?? [];
  const toReplace = unavailableApproved.filter(source => !replaced.includes(source.id)).slice(0, Math.max(0, 8 - replaced.length));
  const replacementKey = toReplace.map(source => source.id).join(",") + "|" + available.slice(0, toReplace.length).map(record => record.id).join(",");
  useEffect(() => {
    if (busy || !toReplace.length || !available.length) return;
    const picks = available.slice(0, toReplace.length);
    let next = project;
    for (const record of picks) next = { ...next, ...approveSource(next, recommendationSource(record)) };
    update({ candidates: next.candidates, approved: next.approved, rejectedSources: next.rejectedSources,
      replacedSources: [...replaced, ...toReplace.map(source => source.id)] });
    studioLog("ACCESSIBLE REPLACEMENT", "approved", project.id, response?.request_id, { unavailable: toReplace.length, added: picks.length });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [replacementKey, busy]);

  const selected = filtered.slice(0, shown).find(record => record.id === selectedId);
  useEffect(() => {
    if (selected) inspector.current?.focus();
  }, [selected]);
  return <div className="studio-stack">
    <div className="studio-review-tabs" role="group" aria-label="Literature review view">
      <button className="studio-step" aria-pressed={view === "discover"} type="button" onClick={() => setView("discover")}>Discover</button>
      <button className="studio-step" aria-pressed={view === "matrix"} type="button" onClick={() => setView("matrix")}>Literature matrix · {project.approved.length}</button>
    </div>
    {view === "matrix" ? <LiteratureMatrix project={project} update={update} /> : <>
    <div className="studio-actions studio-discovery-toolbar">
      <p className="studio-grow">CiteWise searches for studies that match your idea.</p>
      <button className="studio-button secondary" type="button" disabled={busy} onClick={searchAgain}>Search again</button>
    </div>
    {!requested && <p className="studio-note" role="status">Your {project.approved.length} selected
      {project.approved.length === 1 ? " source is" : " sources are"} saved with this project. Choose Search again to look for more studies.</p>}
    {busy && <p className="studio-note" role="status">{page === 1 ? "Finding relevant studies…" : "Looking for more studies…"}</p>}
    {error && <p className="studio-note" role="alert">{error}</p>}
    {response && Object.keys(response.provider_errors).length > 0 && <p className="studio-note" role="status">
      {Object.entries(response.provider_errors).map(([provider, reason]) => `${providerNames[provider] ?? "Academic provider"} · ${reason}.`).join(" ")}
      {results.length > 0 && " Results from available sources are shown below."}
    </p>}
    {response && !busy && !results.length && !error && <p role="status">{Object.keys(response.provider_errors).length ?
      "No recommendations were available from the sources that responded." : "No publications matched the current plan. Try broadening the topic or objectives."}</p>}
    {results.length > 0 && <>
      {replaced.length > 0 && <p className="studio-note" role="status">CiteWise added accessible replacements for {replaced.length} selected
        {replaced.length === 1 ? " source" : " sources"} whose full text could not be retrieved. You can remove any of them below.</p>}
      <div className="studio-actions">
        {recommended.length > 0 && !unavailableApproved.length && <button className="studio-button" type="button"
          onClick={() => approveSelected(recommended)}>Approve {recommended.length} recommended {recommended.length === 1 ? "source" : "sources"}</button>}
        {unavailableApproved.length > 0 && alternatives.length > 0 && <button className="studio-button" type="button"
          onClick={() => approveSelected(alternatives)}>Add {alternatives.length} accessible {alternatives.length === 1 ? "alternative" : "alternatives"} for
          {" "}{unavailableApproved.length} unavailable {unavailableApproved.length === 1 ? "source" : "sources"}</button>}
        <button className="studio-button secondary" type="button"
          onClick={() => approveSelected(filtered.filter(record => checked.includes(record.id)))}
          disabled={!filtered.some(record => checked.includes(record.id))}>Approve selected references</button>
      </div>
      <details className="studio-item"><summary>Filter or sort references</summary>
      <div className="studio-pair">
        <label>Filter recommendations<select value={filter} onChange={event => setFilter(event.target.value)}>
          {["All papers", "Potential foundational work", "Recent development", "Related methods", "Comparative research", "Mentions conflicting evidence", "Topic match", "Open access"]
            .map(option => <option key={option}>{option}</option>)}</select></label>
        <label>Sort by<select value={sort} onChange={event => setSort(event.target.value)}>
          {["Relevance", "Newest", "Oldest"].map(option => <option key={option}>{option}</option>)}</select></label>
      </div>
      <label className="studio-check"><input type="checkbox" checked={hideRejected} onChange={event => setHideRejected(event.target.checked)} /> Hide rejected papers</label>
      </details>
      {!filtered.length && <p role="status">No papers match these filters.</p>}
      {filtered.length > 0 && <div className="studio-table-scroll" tabIndex={0} role="region" aria-label="Scrollable paper results">
        <table className="studio-review-table">
          <thead><tr><th scope="col">Publication</th><th scope="col">Relevance</th><th scope="col">Decision</th></tr></thead>
          <tbody>{filtered.slice(0, shown).map(record => {
            const source = recommendationSource(record);
            const approved = project.candidates.some(item => project.approved.includes(item.id) && sameSource(item, source));
            const rejected = project.rejectedSources?.includes(source.id);
            const official = safeUrl(source.url);
            const fullText = Boolean(source.paperId || safeUrl(source.pdfUrl ?? ""));
            return <tr key={record.id}>
              <th scope="row">
                <button className="studio-paper-select" aria-expanded={selectedId === record.id} type="button"
                  onClick={event => {
                    opener.current = event.currentTarget;
                    setSelectedId(selectedId === record.id ? "" : record.id);
                  }}>{source.title}</button>
                <small>{[source.authors, source.date, source.venue, source.publicationType?.replaceAll("-", " ")].filter(Boolean).join(" · ")}</small>
                <small>{[source.abstract ? "Abstract available" : "No abstract", accessLabel[record.access ?? ""] ?? (fullText ? "Full-text link available" : "Full text unavailable")].join(" · ")}
                  {official && <> · <a href={official} target="_blank" rel="noreferrer">Publication</a></>}</small>
              </th>
              <td><strong>{record.relevance_terms?.length ? record.relevance_terms.join(", ") : "Related subject"}</strong>
                {record.review_basis === "abstract" && record.relevance_excerpt && <small>{record.relevance_excerpt}</small>}
                <small>{record.review_basis === "abstract" ? "Screened using title and abstract" : "Screened using title"}</small></td>
              <td><div className="studio-actions">
                <label className="studio-check"><input type="checkbox" checked={approved || checked.includes(record.id)} disabled={approved || rejected}
                  aria-label={`Select ${source.title}`} onChange={event => setChecked(value => event.target.checked
                    ? [...value, record.id] : value.filter(id => id !== record.id))} /> {approved ? "Approved" : "Select"}</label>
                <button className="studio-button secondary" type="button" disabled={rejected} onClick={() => {
                  setChecked(value => value.filter(id => id !== record.id));
                  removeReference(record);
                }}>{rejected ? "Removed" : "Remove"}</button>
              </div></td>
            </tr>;
          })}</tbody>
        </table>
      </div>}
      {selected && <section className="studio-paper-inspector studio-stack" aria-label="Selected paper" tabIndex={-1} ref={inspector}>
        <div className="studio-actions studio-review-heading"><h3 className="studio-grow">Publication details</h3>
          <button className="studio-button secondary" type="button" onClick={() => { setSelectedId(""); opener.current?.focus(); }}>Close details</button>
        </div>
        <SourceCard source={recommendationSource(selected)}><PaperActions source={recommendationSource(selected)} /></SourceCard>
        {project.claims.filter(claim => claim.status === "Supported" && claim.passageId &&
          project.candidates.some(source => source.id === claim.sourceId && project.approved.includes(source.id) &&
            sameSource(source, recommendationSource(selected)))).map(claim => <p key={claim.id}>Supported in your project · {claim.text}</p>)}
        {selected.methods.length > 0 && <p>Method terms mentioned · {selected.methods.join(", ")}</p>}
        {selected.abstract ? <><h3>Abstract</h3><p>{selected.abstract}</p></> : <p>No abstract is available from the source provider.</p>}
      </section>}
    </>}
    {(filtered.length > shown || response?.has_more) && <button className="studio-button secondary" type="button" disabled={busy} onClick={() => {
      setShown(value => value + 8);
      if (filtered.length <= shown) setPage(value => value + 1);
    }}>Find more references</button>}
    <details className="studio-item">
      <summary>Search Library manually or add a source by URL</summary>
      <SourceWorkspace project={project} update={update} papers={papers} />
    </details>
    </>}
  </div>;
}
