import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import type { Project } from "./model";
import { orchestraRun, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { isActive } from "./runSync";
import { wordDiff } from "./sectionEditing";
import {
  OPERATION_LABEL, REFINE_MODES, STRENGTHS, applySuggestions, proposalText, diffSummary, localSynonyms, modeLabel,
  protectedRanges, readingLabel, scopeRange, textStats, wordAt,
  type Operation, type ProtectedItem, type RefineMode, type RefineResult, type Scope, type Strength, type Suggestion,
} from "./refine";
import "../styles/refine.css";
import { ProtectedContentError, analyzeText, applyRefinement, restoreSection, type ProtectedProblem, type RefineChange } from "./refineApi";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onWrite: (sectionId?: string) => void; onOriginality: () => void;
};
type Tool = "rewrite" | "proofread" | "summarize" | "compare" | "history" | "stats";
type Selection = { sectionId: string; start: number; end: number };
type Layer = { start: number; end: number; className: string; title?: string };

const TOOLS: { id: Tool; label: string; glyph: string }[] = [
  { id: "rewrite", label: "Paraphrase", glyph: "¶" }, { id: "proofread", label: "Grammar", glyph: "✓" },
  { id: "summarize", label: "Summarize", glyph: "≡" }, { id: "compare", label: "Compare modes", glyph: "⇆" },
  { id: "history", label: "History", glyph: "↺" }, { id: "stats", label: "Statistics", glyph: "#" },
];
const QUICK: { label: string; operation: Operation; mode?: RefineMode; strength?: Strength }[] = [
  { label: "Paraphrase", operation: "rewrite" }, { label: "Improve grammar", operation: "rewrite", mode: "grammar", strength: "minimal" },
  { label: "Make academic", operation: "rewrite", mode: "academic" }, { label: "Simplify", operation: "rewrite", mode: "simplify" },
  { label: "Shorten", operation: "rewrite", mode: "shorten" }, { label: "Expand", operation: "rewrite", mode: "expand" },
];
const START_ERRORS: Record<string, string> = {
  "selection required": "Select a sentence or paragraph in the original text first.",
  "refinement scope too long": "This is too long to refine at once. Refine it section by section.",
  "summary scope too long": "This is too long to summarize at once. Summarize one section.",
  "manuscript text required": "There is no manuscript text to refine yet.",
  "synonym target required": "Select a single word to find alternatives.",
};
const KIND_LABEL: Record<string, string> = { citation: "Citation", doi: "DOI", link: "Link", number: "Number", statistic: "Statistic",
  name: "Model / method name", term: "Technical term", equation: "Equation", figure_table: "Figure / table", quotation: "Quotation",
  study: "Study identifier", frozen: "Frozen by you" };
const ELIGIBLE = (title: string, body: string) => body.trim() && !/^references?$|^bibliography$/i.test(title.trim());

function decorate(text: string, layers: Layer[]): ReactNode[] {
  const cuts = new Set([0, text.length]);
  for (const layer of layers) { cuts.add(Math.max(0, layer.start)); cuts.add(Math.min(text.length, layer.end)); }
  const points = [...cuts].sort((a, b) => a - b);
  const out: ReactNode[] = [];
  for (let index = 0; index < points.length - 1; index++) {
    const [from, to] = [points[index], points[index + 1]];
    if (from === to) continue;
    const active = layers.filter(layer => layer.start < to && layer.end > from);
    const piece = text.slice(from, to);
    out.push(active.length ? <span key={from} className={active.map(layer => layer.className).join(" ")}
      title={active.map(layer => layer.title).filter(Boolean).join(" · ") || undefined}>{piece}</span> : piece);
  }
  return out;
}

function offsetIn(container: HTMLElement, node: Node, offset: number) {
  const range = document.createRange();
  range.selectNodeContents(container);
  range.setEnd(node, offset);
  return range.toString().length;
}

const resultOf = (run?: OrchestraRun) => (run?.artifacts ?? []).filter(row => row.role === "polish")
  .map(row => row.data as unknown as RefineResult);
const usageOf = (run?: OrchestraRun) => (run?.artifacts ?? []).reduce((sum, row) => ({
  calls: sum.calls + (row.usage?.dispatch_count ?? 0),
  tokens: sum.tokens + (row.usage?.input_tokens ?? 0) + (row.usage?.output_tokens ?? 0) }), { calls: 0, tokens: 0 });

/** Refine & Polish: optional wording improvements that keep the research content, checked before the author approves them. */
export default function RefineStage({ project, update, accountReady, syncProject, adoptServerCopy, onWrite, onOriginality }: Props) {
  const sections = project.sections.filter(row => ELIGIBLE(row.title, row.body));
  const [tool, setTool] = useState<Tool>("rewrite");
  const [sectionId, setSectionId] = useState(sections[0]?.id ?? "");
  const [scope, setScope] = useState<Scope>("section");
  const [mode, setMode] = useState<RefineMode>("academic");
  const [strength, setStrength] = useState<Strength>("balanced");
  const [instructions, setInstructions] = useState("");
  const [selection, setSelection] = useState<Selection | null>(null);
  const [toolbar, setToolbar] = useState<{ x: number; y: number } | null>(null);
  const [synonyms, setSynonyms] = useState<{ sectionId: string; start: number; end: number; word: string } | null>(null);
  const [runs, setRuns] = useState<Record<string, OrchestraRun>>({});
  const [activeRun, setActiveRun] = useState("");
  const [synonymRun, setSynonymRun] = useState<OrchestraRun>();
  const [summaryRun, setSummaryRun] = useState<OrchestraRun>();
  const [proofRun, setProofRun] = useState<OrchestraRun>();
  const [accepted, setAccepted] = useState<Record<string, Set<string>>>({});
  const [manual, setManual] = useState<string | null>(null);
  const [view, setView] = useState<"original" | "refined">("original");
  const [diffView, setDiffView] = useState<"changes" | "clean">("changes");
  const [analysis, setAnalysis] = useState<{ protected: ProtectedItem[]; suggestions: Suggestion[] }>({ protected: [], suggestions: [] });
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [ignored, setIgnored] = useState<Set<string>>(new Set());
  const [compareModes, setCompareModes] = useState<Set<RefineMode>>(new Set(["academic", "fluency"]));
  const [summaryStyle, setSummaryStyle] = useState<"paragraph" | "key_points">("key_points");
  const [frozenDraft, setFrozenDraft] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [problems, setProblems] = useState<ProtectedProblem[] | null>(null);
  const [notice, setNotice] = useState<{ text: string; outdated: boolean } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const latest = useRef(project);
  latest.current = project;
  const frozen = useMemo(() => project.refineFrozen ?? [], [project.refineFrozen]);
  const section = project.sections.find(row => row.id === sectionId) ?? sections[0];
  const run = runs[activeRun];
  const results = resultOf(run);
  const running = [run, synonymRun, summaryRun, proofRun].some(isActive);

  // Deterministic analysis of the current section (no model): protected items and rule-based proofreading.
  useEffect(() => {
    if (!section || !accountReady) return;
    let stopped = false;
    const timer = window.setTimeout(() => {
      analyzeText(project.id, section.body, frozen).then(value => { if (!stopped) setAnalysis(value); }).catch(() => undefined);
    }, 250);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [project.id, section?.body, section, frozen, accountReady]);

  // Progress for every run this workspace started.
  const poll = useCallback((value: OrchestraRun | undefined, set: (next: OrchestraRun) => void) => {
    if (!value || !isActive(value)) return undefined;
    let stopped = false;
    const timer = window.setTimeout(async () => {
      try { const next = await orchestraRun(project.id, value.id); if (!stopped) set(next); }
      catch { if (!stopped) setError("Progress is temporarily unavailable. Your text is unchanged."); }
    }, 1200);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [project.id]);
  useEffect(() => poll(run, next => setRuns(rows => ({ ...rows, [next.id]: next }))), [run, poll]);
  useEffect(() => poll(synonymRun, setSynonymRun), [synonymRun, poll]);
  useEffect(() => poll(summaryRun, setSummaryRun), [summaryRun, poll]);
  useEffect(() => poll(proofRun, setProofRun), [proofRun, poll]);
  useEffect(() => {
    // Every changed sentence starts accepted; the author can untick any of them.
    for (const result of results) {
      const key = `${activeRun}:${result.section_id}`;
      if (result.status === "proposed" && result.segments && !accepted[key]) {
        setAccepted(rows => ({ ...rows, [key]: new Set(result.segments!.filter(row => row.changed).map(row => row.id)) }));
      }
    }
  }, [results, activeRun, accepted]);

  const allSuggestions = useMemo(() => {
    const model = resultOf(proofRun).flatMap(row => row.suggestions ?? []).filter(row => row.origin === "model");
    const rules = analysis.suggestions.map((row, index) => ({ ...row, id: `r${index}` }));
    const merged = [...rules, ...model.filter(row => !rules.some(rule => row.start < rule.end && row.end > rule.start))
      .map((row, index) => ({ ...row, id: `m${index}` }))];
    return merged.filter(row => !ignored.has(`${row.start}:${row.original}`) && section?.body.slice(row.start, row.end) === row.original)
      .sort((a, b) => a.start - b.start);
  }, [analysis.suggestions, proofRun, ignored, section?.body]);
  if (!sections.length) return <section className="refine-empty studio-panel">
    <h2>Refine & Polish</h2><p>Write or generate the manuscript first. Refine & Polish improves wording once there is text to work on.</p>
    <button className="studio-button" type="button" onClick={() => onWrite()}>Go to Write</button>
  </section>;

  async function act(name: string, work: () => Promise<void>) {
    setBusy(name); setError(""); setProblems(null);
    try { await work(); }
    catch (failure) {
      if (failure instanceof ProtectedContentError) { setProblems(failure.problems); setError(failure.message); }
      else {
        const message = failure instanceof Error ? failure.message : "This action could not be completed.";
        setError((START_ERRORS[message] ?? message) + " Your text is unchanged.");
      }
    } finally { setBusy(""); }
  }

  function rangeFor(kind: Scope, target = selection): [string | undefined, number, number] {
    if (kind === "manuscript") return [undefined, 0, 0];
    const body = section.body;
    if (kind === "section") return [section.id, 0, body.length];
    if (!target || target.sectionId !== section.id) throw new Error("selection required");
    const [start, end] = scopeRange(body, kind, target.start, target.end);
    return [section.id, start, end];
  }

  async function start(operation: Operation, settings: { scope?: Scope; mode?: RefineMode; strength?: Strength; retry?: boolean;
    target?: { start: number; end: number } } = {}) {
    const chosenScope = settings.scope ?? scope;
    const [sid, startAt, endAt] = rangeFor(chosenScope);
    const next = settings.retry ? attempt + 1 : attempt;
    if (settings.retry) setAttempt(next);
    const version = await syncProject(latest.current);
    return startOrchestra(project.id, { version, task: "refine_text", section_id: sid, instructions: "", venue: "article",
      refine: { operation, scope: chosenScope, mode: settings.mode ?? mode, strength: settings.strength ?? strength, frozen,
        instructions: (settings.mode ?? mode) === "custom" ? instructions : "", summary_style: summaryStyle, start: startAt, end: endAt,
        target_start: settings.target?.start ?? 0, target_end: settings.target?.end ?? 0, attempt: next } });
  }

  const requestRewrite = (settings: Parameters<typeof start>[1] = {}) => act("rewrite", async () => {
    const value = await start("rewrite", settings);
    setRuns(rows => ({ ...rows, [value.id]: value }));
    setActiveRun(value.id); setManual(null); setView("refined"); setNotice(null);
  });
  const requestCompare = () => act("compare", async () => {
    let first = "";
    for (const each of compareModes) {
      const value = await start("rewrite", { mode: each });
      setRuns(rows => ({ ...rows, [value.id]: value }));
      first ||= value.id;
    }
    setActiveRun(first); setView("refined");
  });
  const cancel = (value?: OrchestraRun) => value && act("cancel", async () => {
    const next = await performRunAction(project.id, value.id, "cancel");
    setRuns(rows => rows[next.id] ? { ...rows, [next.id]: next } : rows);
  });

  async function saved(response: { version: number; project: Project }, text: string, outdated = true) {
    adoptServerCopy(response.project, response.version);
    setNotice({ text, outdated });
    // Every open suggestion was made for the previous text; the server would refuse it now, so close them all.
    setRuns({}); setActiveRun(""); setProofRun(undefined); setSynonymRun(undefined); setView("original");
    setManual(null); setSelection(null); setSynonyms(null); setChosen(new Set());
  }

  function proposalChanges(): { changes: RefineChange[]; partial: boolean } {
    const changes: RefineChange[] = [];
    let partial = false;
    for (const result of results.filter(row => row.status === "proposed" && row.segments)) {
      const keep = accepted[`${activeRun}:${result.section_id}`] ?? new Set<string>();
      const changed = result.segments!.filter(row => row.changed);
      if (!changed.some(row => keep.has(row.id))) continue;
      partial ||= changed.some(row => !keep.has(row.id));
      // The server compares `original` with the current text and refuses the change if the section was edited since.
      changes.push({ section_id: result.section_id, start: result.start, end: result.end, original: result.original ?? "",
        text: proposalText(result, keep) });
    }
    return { changes, partial };
  }
  const approve = () => act("approve", async () => {
    const { changes, partial } = proposalChanges();
    if (!changes.length) throw new Error("No change is selected.");
    const response = await applyRefinement(project.id, { version: run!.project_version, run_id: run!.id,
      source: partial ? "partial" : "proposal", changes, frozen });
    await saved(response, `Saved. Your previous version is kept in the history.${response.statements_to_verify
      ? ` ${response.statements_to_verify} reworded statement${response.statements_to_verify === 1 ? "" : "s"} will be verified again.` : ""}`,
    response.originality_outdated);
  });
  const reject = () => act("reject", async () => {
    if (run) await performRunAction(project.id, run.id, "review", { version: run.project_version, decision: "rejected" });
    setRuns(rows => { const next = { ...rows }; delete next[activeRun]; return next; });
    setActiveRun(""); setView("original");
  });
  const saveManual = (confirm = false) => act("manual", async () => {
    const result = results[0];
    const body = section.body;
    const [startAt, endAt] = result && result.section_id === section.id ? [result.start, result.end] : [0, body.length];
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, run_id: null, source: "manual", frozen,
      changes: [{ section_id: section.id, start: startAt, end: endAt, original: body.slice(startAt, endAt), text: manual ?? "" }],
      confirm_protected_changes: confirm });
    await saved(response, "Your edit is saved. The previous version is kept in the history.", response.originality_outdated);
  });
  const applySynonym = (text: string) => synonyms && act("synonym", async () => {
    const body = section.body;
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, source: "synonym", frozen,
      changes: [{ section_id: section.id, start: synonyms.start, end: synonyms.end, original: body.slice(synonyms.start, synonyms.end), text }] });
    await saved(response, `Replaced “${synonyms.word}” with “${text}”.`, response.originality_outdated);
  });
  const moreSynonyms = () => synonyms && act("synonyms", async () => {
    const [startAt, endAt] = scopeRange(section.body, "sentence", synonyms.start, synonyms.end);
    const value = await startOrchestra(project.id, { version: await syncProject(latest.current), task: "refine_text", section_id: section.id,
      instructions: "", venue: "article", refine: { operation: "synonyms", scope: "sentence", mode, strength, frozen, start: startAt, end: endAt,
        target_start: synonyms.start, target_end: synonyms.end } });
    setSynonymRun(value);
  });
  const acceptSuggestions = (rows: Suggestion[]) => act("suggestions", async () => {
    const fixes = rows.filter(row => row.replacement !== null);
    if (!fixes.length) throw new Error("These suggestions have no automatic correction. Edit the text directly.");
    const version = await syncProject(latest.current);
    const body = section.body;
    const response = await applyRefinement(project.id, { version, source: "suggestions", frozen,
      changes: [{ section_id: section.id, start: 0, end: body.length, original: body, text: applySuggestions(body, 0, body.length, fixes) }] });
    await saved(response, `${fixes.length} correction${fixes.length === 1 ? "" : "s"} saved.`, response.originality_outdated);
  });
  const undo = (sid: string) => act("undo", async () => {
    const version = await syncProject(latest.current);
    const response = await restoreSection(project.id, { version, section_id: sid });
    await saved(response, "The previous version is restored.", true);
  });
  const freeze = (term: string) => {
    const value = term.trim().replace(/\s+/g, " ").slice(0, 80);
    if (value && !frozen.includes(value) && frozen.length < 40) update({ refineFrozen: [...frozen, value] });
    setFrozenDraft("");
  };

  function onSelect(event: MouseEvent<HTMLDivElement>, sid: string) {
    const picked = window.getSelection();
    if (!picked || picked.isCollapsed || !picked.rangeCount) { setToolbar(null); return; }
    const range = picked.getRangeAt(0);
    const container = event.currentTarget;
    if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) return;
    const startAt = offsetIn(container, range.startContainer, range.startOffset);
    const endAt = offsetIn(container, range.endContainer, range.endOffset);
    if (endAt <= startAt) return;
    setSectionId(sid); setSelection({ sectionId: sid, start: startAt, end: endAt }); setSynonyms(null);
    if (scope === "section" || scope === "manuscript") setScope("sentence");
    const box = range.getBoundingClientRect();
    const host = container.closest(".refine-panes")!.getBoundingClientRect();
    setToolbar({ x: Math.max(8, box.left - host.left), y: box.top - host.top - 46 });
  }
  function findSynonyms() {
    if (!selection) return;
    const word = wordAt(section.body, selection.start, selection.end);
    setToolbar(null);
    if (!word) { setError("Select a single word to find alternatives."); return; }
    const isProtected = analysis.protected.some(item => protectedRanges(section.body, [item])
      .some(row => row.start < word.end && row.end > word.start));
    if (isProtected) { setError(`“${word.word}” is protected research content, so CiteWise does not offer synonyms for it.`); return; }
    setSynonyms({ sectionId: section.id, ...word }); setSynonymRun(undefined);
  }

  // Original text: protected items, the selection and grammar findings are highlighted.
  const originalLayers = (sid: string, body: string): Layer[] => {
    const layers: Layer[] = protectedRanges(body, analysis.protected).map(row => ({ start: row.start, end: row.end,
      className: "refine-protected", title: `${KIND_LABEL[row.item.kind] ?? row.item.kind}: ${row.item.reason}` }));
    if (sid === section.id && tool === "proofread") layers.push(...allSuggestions.map(row => ({ start: row.start, end: row.end,
      className: row.severity === "error" ? "refine-issue-error" : "refine-issue-style", title: row.explanation })));
    if (selection && selection.sectionId === sid) {
      const [from, to] = scope === "sentence" || scope === "paragraph" ? scopeRange(body, scope, selection.start, selection.end)
        : [selection.start, selection.end];
      layers.push({ start: from, end: to, className: "refine-selected" });
    }
    if (synonyms && synonyms.sectionId === sid) layers.push({ start: synonyms.start, end: synonyms.end, className: "refine-target" });
    return layers;
  };
  const shown = scope === "manuscript" ? sections : [section];
  const proposed = results.filter(row => row.status === "proposed" && row.segments?.some(segment => segment.changed));
  const unchanged = run?.status === "awaiting_review" && results.length > 0 && !proposed.length && results.every(row => row.status === "proposed");
  const failed = results.filter(row => row.status === "failed");
  const refinedText = proposed.map(row => proposalText(row, accepted[`${activeRun}:${row.section_id}`] ?? new Set())).join("\n\n");
  const originalText = proposed.length ? proposed.map(row => row.original ?? "").join("\n\n")
    : shown.map(row => row.body).join("\n\n");
  const statsBefore = textStats(originalText);
  const statsAfter = proposed.length ? textStats(refinedText) : null;
  const totals = diffSummary(proposed.flatMap(row => (row.segments ?? []).filter(item => item.changed)
    .flatMap(item => wordDiff(item.before, item.after))));
  const usage = usageOf(run);
  const protectedByKind = Object.entries(analysis.protected.reduce<Record<string, ProtectedItem[]>>((groups, item) => {
    (groups[item.kind] ??= []).push(item); return groups; }, {}));
  const history = [...(project.refinements ?? [])].reverse();
  const undoable = new Set(Object.entries(project.sectionHistory ?? {}).filter(([, rows]) => rows.length).map(([sid]) => sid));
  const titleOf = (sid: string) => project.sections.find(row => row.id === sid)?.title ?? "Removed section";
  const summary = resultOf(summaryRun)[0];
  const synonymResult = resultOf(synonymRun)[0];

  return <section className="refine" aria-label="Refine and polish">
    <nav className="refine-rail" aria-label="Refine tools">
      {TOOLS.map(item => <button key={item.id} type="button" className="refine-rail-item" aria-pressed={tool === item.id}
        onClick={() => setTool(item.id)}><span aria-hidden="true">{item.glyph}</span>{item.label}</button>)}
    </nav>

    <div className="refine-main">
      <header className="refine-controls">
        <div className="refine-row">
          <label className="refine-field"><span>Section</span>
            <select value={scope === "manuscript" ? "__all" : section.id} onChange={event => {
              if (event.target.value === "__all") setScope("manuscript");
              else { setSectionId(event.target.value); if (scope === "manuscript") setScope("section"); }
              setSelection(null); setSynonyms(null);
            }}>
              <option value="__all">Whole manuscript ({sections.length} sections)</option>
              {sections.map(row => <option key={row.id} value={row.id}>{row.title || "Untitled section"}</option>)}
            </select></label>
          <div className="refine-segmented" role="radiogroup" aria-label="Scope">
            {(["manuscript", "section", "paragraph", "sentence"] as Scope[]).map(item => <button key={item} type="button" role="radio"
              aria-checked={scope === item} onClick={() => setScope(item)}>{item[0].toUpperCase() + item.slice(1)}</button>)}
          </div>
        </div>
        {(tool === "rewrite" || tool === "compare") && <>
          <div className="refine-modes" role={tool === "rewrite" ? "radiogroup" : "group"} aria-label="Writing mode">
            {REFINE_MODES.map(item => {
              const on = tool === "rewrite" ? mode === item.id : compareModes.has(item.id);
              return <button key={item.id} type="button" role={tool === "rewrite" ? "radio" : undefined}
                aria-checked={tool === "rewrite" ? on : undefined} aria-pressed={tool === "compare" ? on : undefined}
                className="refine-mode" title={item.hint} onClick={() => tool === "rewrite" ? setMode(item.id) : setCompareModes(rows => {
                  const next = new Set(rows);
                  if (next.has(item.id)) next.delete(item.id); else if (next.size < 3) next.add(item.id);
                  return next;
                })}>{item.label}</button>;
            })}
          </div>
          <div className="refine-row">
            <label className="refine-strength"><span>Strength <strong>{STRENGTHS.find(row => row.id === strength)!.label}</strong>
              <small>{STRENGTHS.find(row => row.id === strength)!.hint}</small></span>
              <input type="range" min={0} max={4} step={1} value={STRENGTHS.findIndex(row => row.id === strength)}
                aria-valuetext={STRENGTHS.find(row => row.id === strength)!.label}
                onChange={event => setStrength(STRENGTHS[Number(event.target.value)].id)} />
              <span className="refine-ticks" aria-hidden="true">{STRENGTHS.map(row => <i key={row.id}>{row.label}</i>)}</span>
            </label>
            {tool === "rewrite" && mode === "custom" && <label className="refine-field refine-custom"><span>Your instruction</span>
              <input maxLength={600} value={instructions} placeholder="For example: use British spelling and shorter sentences"
                onChange={event => setInstructions(event.target.value)} /></label>}
            <div className="refine-go">
              {tool === "rewrite" ? <button className="studio-button" type="button" disabled={!accountReady || !!busy || running
                || (mode === "custom" && !instructions.trim())} onClick={() => void requestRewrite()}>
                {busy === "rewrite" ? "Starting…" : "Refine"}</button>
                : <button className="studio-button" type="button" disabled={!accountReady || !!busy || running || compareModes.size < 2}
                  onClick={() => void requestCompare()}>{busy === "compare" ? "Starting…" : `Compare ${compareModes.size} modes`}</button>}
              <small>{tool === "compare" ? "Runs one suggestion per mode, only when you ask." : "Uses the configured writing model. Nothing is saved until you approve."}</small>
            </div>
          </div>
        </>}
      </header>

      {error && <div role="alert" className="refine-alert">{error}
        {problems && <ul>{problems.map(row => <li key={row.section_id}>{titleOf(row.section_id)}:{" "}
          {[...row.missing_protected.map(text => `“${text}” would be changed or removed`), ...row.new_numbers.map(text => `new number ${text}`)].join("; ")}</li>)}</ul>}
        {problems && manual !== null && <button type="button" className="studio-button secondary" onClick={() => void saveManual(true)}>
          Save anyway as my own edit</button>}
      </div>}
      {notice && <div role="status" className="refine-notice"><p><strong>{notice.text}</strong>
        {notice.outdated && " The originality report no longer matches this text; run the check again."}</p>
        <button type="button" className="studio-button" onClick={onOriginality}>Continue to Originality Check</button></div>}

      <div className="refine-switch" role="tablist" aria-label="Pane">
        {(["original", "refined"] as const).map(item => <button key={item} type="button" role="tab" aria-selected={view === item}
          onClick={() => setView(item)}>{item === "original" ? "Original" : "Refined"}</button>)}
      </div>
      <div className="refine-panes" data-view={view}>
        <article className="refine-pane refine-original" aria-label="Original text">
          <header><h3>Original</h3><span>{statsBefore.words} words</span></header>
          {shown.map(row => <div key={row.id} className="refine-block">
            {shown.length > 1 && <h4>{row.title}</h4>}
            <div className="refine-text" data-section={row.id} onMouseUp={event => onSelect(event, row.id)}>{decorate(row.body, originalLayers(row.id, row.body))}</div>
          </div>)}
          {toolbar && selection && <div className="refine-toolbar" role="toolbar" aria-label="Selected text" style={{ left: toolbar.x, top: Math.max(0, toolbar.y) }}>
            {QUICK.map(item => <button key={item.label} type="button" disabled={!accountReady || running} onClick={() => {
              setToolbar(null); setTool("rewrite"); if (item.mode) setMode(item.mode); if (item.strength) setStrength(item.strength);
              void requestRewrite({ scope: scope === "paragraph" ? "paragraph" : "sentence", mode: item.mode, strength: item.strength });
            }}>{item.label}</button>)}
            <button type="button" onClick={findSynonyms}>Find synonyms</button>
            <button type="button" onClick={() => { freeze(section.body.slice(selection.start, selection.end)); setToolbar(null); }}>Freeze</button>
          </div>}
          {synonyms && <div className="refine-popover" role="dialog" aria-label={`Alternatives for ${synonyms.word}`}>
            <header><strong>“{synonyms.word}”</strong><button type="button" aria-label="Close" onClick={() => setSynonyms(null)}>×</button></header>
            <p className="refine-muted">Common academic alternatives (no AI)</p>
            <div className="refine-chips">{localSynonyms(synonyms.word).map(text => <button key={text} type="button" className="refine-chip"
              disabled={!!busy} onClick={() => void applySynonym(text)}>{text}</button>)}
              {!localSynonyms(synonyms.word).length && <span className="refine-muted">None listed for this word.</span>}</div>
            {synonymResult?.status === "proposed" && <><p className="refine-muted">In this sentence (writing model)</p>
              <div className="refine-chips">{(synonymResult.alternatives ?? []).map(row => <button key={row.text} type="button"
                className="refine-chip" title={row.note} disabled={!!busy} onClick={() => void applySynonym(row.text)}>{row.text}</button>)}</div></>}
            {synonymResult?.status === "failed" && <p className="refine-muted">{synonymResult.failures?.[0]?.message}</p>}
            {!synonymRun ? <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy} onClick={() => void moreSynonyms()}>
              Suggest alternatives for this sentence (uses AI)</button>
              : isActive(synonymRun) && <p role="status" className="refine-muted"><span className="studio-spinner" aria-hidden="true" /> Finding alternatives…</p>}
          </div>}
        </article>

        <article className="refine-pane refine-refined" aria-label="Refined text">
          <header><h3>Refined <small>not saved</small></h3>
            {proposed.length > 0 && <div className="refine-segmented small" role="radiogroup" aria-label="Display">
              {(["changes", "clean"] as const).map(item => <button key={item} type="button" role="radio" aria-checked={diffView === item}
                onClick={() => setDiffView(item)}>{item === "changes" ? "Show changes" : "Clean text"}</button>)}</div>}
          </header>
          {Object.keys(runs).length > 1 && <div className="refine-tabs" role="tablist" aria-label="Compared modes">
            {Object.values(runs).map(item => {
              const first = resultOf(item)[0];
              return <button key={item.id} type="button" role="tab" aria-selected={item.id === activeRun} onClick={() => setActiveRun(item.id)}>
                {modeLabel(first?.mode) || "Suggestion"}{isActive(item) ? " …" : first?.status === "failed" ? " · failed" : ""}</button>;
            })}</div>}
          {!run && manual === null && <div className="refine-placeholder">
            <p>Choose a mode and strength, then <strong>Refine</strong>. Or select text in the original for quick actions.</p>
            <p className="refine-muted">Citations, numbers, model names, equations, quotations and figure references are locked and checked after every suggestion.</p>
            <button type="button" className="studio-button secondary" onClick={() => { setManual(section.body); setView("refined"); }}>Edit manually</button>
          </div>}
          {run && isActive(run) && <div role="status" className="refine-progress"><span className="studio-spinner" aria-hidden="true" />
            <div><strong>Refining{run.stages.length > 1 ? ` section ${Math.min(run.cursor + 1, run.stages.length)} of ${run.stages.length}` : ""}…</strong>
              <p>Locking protected content, rewriting, then checking numbers, citations, qualifiers and meaning.</p></div>
            <button type="button" className="studio-button secondary" onClick={() => void cancel(run)}>Cancel</button></div>}
          {run && (run.status === "failed" || run.status === "cancelled") && <div className="refine-failed" role="status">
            <strong>{run.status === "cancelled" ? "Cancelled." : "The suggestion could not be completed."}</strong>
            <p>{run.status === "failed" ? `(${(run.reason ?? "unavailable").replaceAll("_", " ")}) ` : ""}Your text is unchanged.</p>
            <div className="studio-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy}
              onClick={() => void requestRewrite({ mode: results[0]?.mode, retry: true })}>Try again</button>
              <button type="button" className="studio-button secondary" onClick={() => setManual(section.body)}>Edit manually</button></div>
          </div>}
          {unchanged && <div className="refine-placeholder" role="status">
            <p><strong>No changes suggested.</strong> This text already fits the {modeLabel(results[0]?.mode).toLowerCase()} mode at this strength.</p>
            <div className="studio-actions"><button type="button" className="studio-button secondary" disabled={!accountReady || !!busy}
              onClick={() => void requestRewrite({ mode: results[0]?.mode, strength: results[0]?.strength, retry: true })}>Try another version</button>
              <button type="button" className="studio-button secondary" onClick={() => void reject()}>Dismiss</button></div>
          </div>}
          {failed.length > 0 && run?.status === "awaiting_review" && <div className="refine-failed" role="status">
            <strong>Not offered: the suggestion did not pass the checks.</strong>
            {failed.map(row => <div key={row.section_id}>
              {failed.length > 1 && <h4>{row.section_title}</h4>}
              <ul>{Object.entries((row.failures ?? []).reduce<Record<string, number>>((counts, item) => {
                counts[item.message] = (counts[item.message] ?? 0) + 1; return counts; }, {})).slice(0, 6).map(([message, count]) =>
                <li key={message}>{message}{count > 1 ? ` (${count} sentences)` : ""}</li>)}</ul>
            </div>)}
            <p>Nothing was changed. Try a lower strength or another mode, or edit the text yourself.</p>
            <div className="studio-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy}
              onClick={() => void requestRewrite({ mode: failed[0].mode, strength: failed[0].strength, retry: true })}>Try again</button>
              <button type="button" className="studio-button secondary" onClick={() => setManual(failed[0].original ?? section.body)}>Edit manually</button>
              <button type="button" className="studio-button secondary" onClick={() => void reject()}>Dismiss</button></div>
          </div>}
          {manual !== null && <div className="refine-manual">
            <label><span>Your edit</span><textarea value={manual} rows={12} onChange={event => setManual(event.target.value)} /></label>
            <div className="studio-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy} onClick={() => void saveManual()}>
              {busy === "manual" ? "Saving…" : "Save my edit"}</button>
              <button type="button" className="studio-button secondary" onClick={() => setManual(null)}>Discard edit</button></div>
          </div>}
          {manual === null && proposed.map(result => {
            const key = `${activeRun}:${result.section_id}`;
            const keep = accepted[key] ?? new Set<string>();
            const original = result.original ?? "";
            return <div key={result.section_id} className="refine-block">
              {proposed.length > 1 && <h4>{result.section_title}</h4>}
              <div className="refine-text refine-diff">
                {result.segments!.map((segment, index) => {
                  const gap = original.slice(segment.end - result.start, (result.segments![index + 1]?.start ?? result.end) - result.start);
                  if (!segment.changed) return <span key={segment.id}>{segment.before}{gap}</span>;
                  const on = keep.has(segment.id);
                  return <span key={segment.id}><span className={`refine-change${on ? "" : " off"}`}>
                    {diffView === "clean" ? (on ? segment.after : segment.before) : wordDiff(segment.before, segment.after).map((part, at) =>
                      part.kind === "same" ? part.text : <span key={at} className={part.kind === "added" ? "refine-added" : "refine-removed"}>{part.text}</span>)}
                    <button type="button" className="refine-toggle" aria-pressed={on} aria-label={on ? "Reject this change" : "Accept this change"}
                      onClick={() => setAccepted(rows => { const next = new Set(keep); if (on) next.delete(segment.id); else next.add(segment.id);
                        return { ...rows, [key]: next }; })}>{on ? "✓" : "↺"}</button></span>{gap}</span>;
                })}
              </div>
            </div>;
          })}
          {manual === null && proposed.length > 0 && <footer className="refine-approve">
            <ul className="refine-checks">
              <li className="ok">Protected content unchanged</li>
              <li className={results.some(row => row.checks?.semantic?.status === "checked") ? "ok" : "info"}>
                {results.some(row => row.checks?.semantic?.status === "checked") ? "Meaning checked locally (similarity model)" : "Local meaning check unavailable"}</li>
              <li className={results.some(row => row.checks?.verification?.status === "checked") ? "ok" : "info"}>{
                results.some(row => row.checks?.verification?.status === "checked") ? "Changed statements verified against their sources"
                  : results.some(row => row.checks?.verification?.status === "deferred") ? "Light edit: statements re-checked in final verification"
                  : "No cited statements changed"}</li>
            </ul>
            <p className="refine-muted">{totals.modified} modified · {totals.added} added · {totals.removed} removed · {totals.kept} kept words
              {usage.calls ? ` · ${usage.calls} model call${usage.calls === 1 ? "" : "s"}${usage.tokens ? `, ${usage.tokens.toLocaleString()} tokens` : ""}` : " · reused, no new model call"}</p>
            <div className="studio-actions">
              <button type="button" className="studio-button" disabled={!accountReady || !!busy} onClick={() => void approve()}>
                {busy === "approve" ? "Saving…" : "Approve and save"}</button>
              <button type="button" className="studio-button secondary" disabled={!!busy} onClick={() => void reject()}>Reject</button>
              <button type="button" className="studio-button secondary" onClick={() => setManual(refinedText)}>Edit manually</button>
              <button type="button" className="studio-button secondary" onClick={() => void navigator.clipboard?.writeText(refinedText)}>Copy</button>
              <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy}
                onClick={() => void requestRewrite({ mode: results[0]?.mode, strength: results[0]?.strength, retry: true })}>Another version</button>
            </div>
            <p className="refine-muted">Rewording does not make text original and is not a way to avoid plagiarism checks. Cite your sources.</p>
          </footer>}
        </article>
      </div>
    </div>

    <aside className="refine-side" aria-label="Details">
      <section className="refine-card">
        <h3>Protected content <span className="refine-count">{analysis.protected.length}</span></h3>
        <p className="refine-muted">Locked during every rewrite and checked again before saving.</p>
        <div className="refine-protected-list">{protectedByKind.map(([kind, items]) => <details key={kind} open={items.length <= 6}>
          <summary>{KIND_LABEL[kind] ?? kind} <span>{items.length}</span></summary>
          <p className="refine-muted">{items[0].reason}</p>
          <div className="refine-chips">{items.slice(0, 30).map(item => <span key={item.text} className={`refine-chip locked kind-${kind}`}>
            {item.text}{kind === "frozen" && <button type="button" aria-label={`Unfreeze ${item.text}`}
              onClick={() => update({ refineFrozen: frozen.filter(term => term !== item.text) })}>×</button>}</span>)}</div>
        </details>)}</div>
        <form className="refine-freeze" onSubmit={event => { event.preventDefault(); freeze(frozenDraft); }}>
          <input aria-label="Term to freeze" placeholder="Freeze a term…" maxLength={80} value={frozenDraft} onChange={event => setFrozenDraft(event.target.value)} />
          <button type="submit" className="studio-button secondary" disabled={!frozenDraft.trim()}>Freeze</button>
        </form>
      </section>

      {tool === "proofread" && <section className="refine-card">
        <h3>Grammar and style <span className="refine-count">{allSuggestions.length}</span></h3>
        <p className="refine-muted">Rule checks run instantly without AI. A deeper check uses the writing model.</p>
        {(["error", "suggestion"] as const).map(severity => {
          const rows = allSuggestions.filter(row => row.severity === severity);
          return rows.length > 0 && <div key={severity} className="refine-suggestions">
            <h4>{severity === "error" ? "Errors" : "Style suggestions"}</h4>
            {rows.map(row => <div key={row.id} className={`refine-suggestion ${severity}`}>
              <label><input type="checkbox" checked={chosen.has(row.id!)} disabled={row.replacement === null}
                onChange={() => setChosen(set => { const next = new Set(set); if (next.has(row.id!)) next.delete(row.id!); else next.add(row.id!); return next; })} />
                <span className="refine-pill">{row.category}</span>{row.origin === "model" && <span className="refine-pill ai">AI</span>}</label>
              <p><del>{row.original}</del>{row.replacement !== null && <> → <ins>{row.replacement || "(remove)"}</ins></>}</p>
              <p className="refine-muted">{row.explanation}</p>
              <div className="refine-inline">{row.replacement !== null && <button type="button" disabled={!!busy} onClick={() => void acceptSuggestions([row])}>Accept</button>}
                <button type="button" onClick={() => setIgnored(set => new Set(set).add(`${row.start}:${row.original}`))}>Ignore</button></div>
            </div>)}
          </div>;
        })}
        {!allSuggestions.length && <p className="refine-muted">No issues found by the rule checks in this section.</p>}
        <div className="studio-actions">
          <button type="button" className="studio-button" disabled={!chosen.size || !!busy}
            onClick={() => void acceptSuggestions(allSuggestions.filter(row => chosen.has(row.id!)))}>Accept selected ({chosen.size})</button>
          <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy || isActive(proofRun)}
            onClick={() => void act("proofread", async () => setProofRun(await start("proofread", { scope: "section" })))}>
            {isActive(proofRun) ? "Checking…" : "Deeper check (uses AI)"}</button>
        </div>
      </section>}

      {tool === "summarize" && <section className="refine-card">
        <h3>Summary</h3>
        <p className="refine-muted">Summarizes the {scope === "manuscript" ? "manuscript" : scope === "section" ? "section" : "selection"} without adding claims. Never replaces your text.</p>
        <div className="refine-segmented small" role="radiogroup" aria-label="Summary style">
          {(["key_points", "paragraph"] as const).map(item => <button key={item} type="button" role="radio" aria-checked={summaryStyle === item}
            onClick={() => setSummaryStyle(item)}>{item === "key_points" ? "Key points" : "Paragraph"}</button>)}</div>
        <button type="button" className="studio-button" disabled={!accountReady || !!busy || isActive(summaryRun)}
          onClick={() => void act("summarize", async () => setSummaryRun(await start("summarize", { scope: scope === "manuscript" ? "section" : scope })))}>
          {isActive(summaryRun) ? "Summarizing…" : "Summarize (uses AI)"}</button>
        {summary?.status === "proposed" && <div className="refine-summary">
          {summary.summary && <p>{summary.summary}</p>}
          {!!summary.points?.length && <ul>{summary.points.map(point => <li key={point}>{point}</li>)}</ul>}
          <button type="button" className="studio-button secondary" onClick={() => void navigator.clipboard?.writeText(
            [summary.summary, ...(summary.points ?? []).map(point => `• ${point}`)].filter(Boolean).join("\n"))}>Copy summary</button>
        </div>}
        {summary?.status === "failed" && <p className="refine-alert">{summary.failures?.[0]?.message} No summary is shown.</p>}
      </section>}

      {tool === "compare" && <section className="refine-card">
        <h3>Compare modes</h3>
        <p className="refine-muted">Pick two or three modes above. Each makes one request; asking again for the same text and settings reuses the earlier result.</p>
        <ul className="refine-usage">{Object.values(runs).map(item => {
          const first = resultOf(item)[0]; const each = usageOf(item);
          return <li key={item.id}><strong>{modeLabel(first?.mode) || "Pending"}</strong>
            <span>{isActive(item) ? "running" : first?.status ?? item.status}</span><span>{each.calls} call{each.calls === 1 ? "" : "s"}</span></li>;
        })}</ul>
      </section>}

      {(tool === "stats" || tool === "rewrite" || tool === "compare") && <section className="refine-card">
        <h3>Statistics</h3>
        <dl className="refine-stats">
          <div><dt>Words</dt><dd>{statsBefore.words}{statsAfter && <> → {statsAfter.words} <em>({statsAfter.words - statsBefore.words >= 0 ? "+" : ""}{statsAfter.words - statsBefore.words})</em></>}</dd></div>
          <div><dt>Characters</dt><dd>{statsBefore.characters}{statsAfter && <> → {statsAfter.characters}</>}</dd></div>
          <div><dt>Sentences</dt><dd>{statsBefore.sentences}{statsAfter && <> → {statsAfter.sentences}</>}</dd></div>
          <div><dt>Paragraphs</dt><dd>{statsBefore.paragraphs}{statsAfter && <> → {statsAfter.paragraphs}</>}</dd></div>
          <div><dt>Avg. sentence</dt><dd>{statsBefore.averageSentence}{statsAfter && <> → {statsAfter.averageSentence}</>} words</dd></div>
          <div><dt>Sentences over 35 words</dt><dd>{statsBefore.longSentences}{statsAfter && <> → {statsAfter.longSentences}</>}</dd></div>
          <div><dt>Reading ease</dt><dd>{statsBefore.readingEase ?? "–"}{statsAfter && <> → {statsAfter.readingEase ?? "–"}</>}
            <small>{readingLabel(statsAfter?.readingEase ?? statsBefore.readingEase)}</small></dd></div>
        </dl>
        {tool === "stats" && statsBefore.repeated.length > 0 && <><h4>Frequently repeated words</h4>
          <div className="refine-chips">{statsBefore.repeated.map(row => <span key={row.word} className="refine-chip">{row.word} ×{row.count}</span>)}</div></>}
        <p className="refine-muted">Counts and the Flesch formula only; not a quality, originality or AI-authorship score.</p>
      </section>}

      {tool === "history" && <section className="refine-card">
        <h3>History</h3>
        {!history.length && <p className="refine-muted">Approved refinements appear here. Each keeps the previous version so you can undo it.</p>}
        <ol className="refine-history">{history.slice(0, 40).map((row, index) => <li key={row.id} className={row.status}>
          <div><strong>{titleOf(row.sectionId)}</strong>
            <span>{OPERATION_LABEL[row.source] ?? row.source}{row.mode ? ` · ${modeLabel(row.mode)}` : ""}{row.strength ? ` · ${row.strength}` : ""}</span></div>
          <small>{new Date(row.created).toLocaleString()} · {row.wordsBefore} → {row.wordsAfter} words{row.status === "restored" ? " · restored" : ""}</small>
          {row.status === "applied" && undoable.has(row.sectionId) && history.findIndex(item => item.sectionId === row.sectionId) === index &&
            <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy} onClick={() => void undo(row.sectionId)}>Undo</button>}
        </li>)}</ol>
      </section>}
    </aside>
  </section>;
}
