import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { FOCUS_MODE_EVENT } from "../components/WorkspaceLayout";
import "../styles/refine.css";
import type { Project } from "./model";
import { orchestraRun, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { isActive } from "./runSync";
import { wordDiff } from "./sectionEditing";
import {
  BETA_MODES, OPERATION_LABEL, PRIMARY_MODES, REFINE_MODES, STRENGTHS, applySuggestions, diffSummary, failureAdvice, historyPairs,
  localSynonyms, modeLabel, proposalText, protectedRanges, readableDiff, readingLabel, scopeRange, textStats, wordAt,
  type Operation, type ProtectedItem, type RefineMode, type RefineResult, type Scope, type Strength, type Suggestion,
} from "./refine";
import {
  ProtectedContentError, analyzeText, applyRefinement, checkCandidate, restoreSection, type CandidateCheck, type ProtectedProblem,
  type RefineChange,
} from "./refineApi";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onWrite: (sectionId?: string) => void; onOriginality: () => void;
};
type Drawer = "protected" | "grammar" | "summary" | "compare" | "history" | "stats";
type Selection = { sectionId: string; start: number; end: number };
type Layer = { start: number; end: number; className: string; title?: string; id?: string };
type Queue = { order: string[]; runs: Record<string, string> };
type StartSettings = { scope?: Scope; mode?: RefineMode; strength?: Strength; retry?: boolean; sectionId?: string; range?: [number, number];
  target?: { start: number; end: number } };

const DRAWERS: { id: Drawer; label: string; glyph: string }[] = [
  { id: "grammar", label: "Grammar", glyph: "✓" }, { id: "summary", label: "Summarize", glyph: "≡" },
  { id: "compare", label: "Compare", glyph: "⇆" }, { id: "history", label: "History", glyph: "↺" }, { id: "stats", label: "Statistics", glyph: "#" },
];
const QUICK: { label: string; mode?: RefineMode; strength?: Strength }[] = [
  { label: "Paraphrase" }, { label: "Improve grammar", mode: "grammar", strength: "minimal" }, { label: "Make academic", mode: "academic" },
  { label: "Simplify", mode: "simplify" }, { label: "Shorten", mode: "shorten" }, { label: "Expand", mode: "expand" },
];
const START_ERRORS: Record<string, string> = {
  "selection required": "Select a sentence or paragraph in the original text first.",
  "refinement scope too long": "This is too long to refine at once. Choose a section or a paragraph.",
  "summary scope too long": "This is too long to summarize at once. Summarize one section.",
  "manuscript text required": "There is no manuscript text to refine yet.",
  "synonym target required": "Select a single word to find alternatives.",
};
const KIND_LABEL: Record<string, string> = { citation: "Citations", doi: "DOIs", link: "Links", number: "Numerical values",
  statistic: "Statistics", name: "Algorithms and model names", term: "Technical terms", equation: "Equations",
  figure_table: "Figure and table references", quotation: "Quotations", study: "Study identifiers", method: "Methods", literal: "Protected text", frozen: "Frozen by you" };
const QUEUE_LABEL = { waiting: "waiting", running: "refining…", failed: "failed", review: "ready for review", done: "no changes needed" };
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
    const anchor = active.find(layer => layer.id && layer.start === from)?.id;
    out.push(active.length ? <span key={from} id={anchor} className={active.map(layer => layer.className).join(" ")}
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
const usageOf = (runs: (OrchestraRun | undefined)[]) => runs.flatMap(run => run?.artifacts ?? []).reduce((sum, row) => ({
  calls: sum.calls + (row.usage?.dispatch_count ?? 0),
  tokens: sum.tokens + (row.usage?.input_tokens ?? 0) + (row.usage?.output_tokens ?? 0) }), { calls: 0, tokens: 0 });
const changedOf = (result: RefineResult) => (result.segments ?? []).some(row => row.changed);
const diffNodes = (before: string, after: string) => readableDiff(wordDiff(before, after)).map((part, at) => part.kind === "same" ? part.text
  : <span key={at} className={part.kind === "added" ? "rf-ins" : `rf-del${part.gap ? " gap" : ""}`}>{part.text}</span>);

/** Refine & Polish: optional wording improvements that keep the research content, checked before the author approves them. */
export default function RefineStage({ project, update, accountReady, syncProject, adoptServerCopy, onWrite, onOriginality }: Props) {
  const sections = project.sections.filter(row => ELIGIBLE(row.title, row.body));
  const [sectionId, setSectionId] = useState(sections[0]?.id ?? "");
  const [scope, setScope] = useState<Scope>("section");
  const [mode, setMode] = useState<RefineMode>("academic");
  const [strength, setStrength] = useState<Strength>("balanced");
  const [instructions, setInstructions] = useState("");
  const [moreOpen, setMoreOpen] = useState(false);
  const [drawer, setDrawer] = useState<Drawer | null>(null);
  const [focus, setFocus] = useState(false);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [toolbar, setToolbar] = useState<{ x: number; top: number; bottom: number } | null>(null);
  const [toolbarPlace, setToolbarPlace] = useState<{ left: number; top: number } | null>(null);
  const [synonyms, setSynonyms] = useState<{ sectionId: string; start: number; end: number; word: string } | null>(null);
  const [runs, setRuns] = useState<Record<string, OrchestraRun>>({});
  const [review, setReview] = useState<string[]>([]);  // runs whose suggestions are shown
  const [compared, setCompared] = useState<string[]>([]);
  const [queue, setQueue] = useState<Queue | null>(null);
  const [synonymRun, setSynonymRun] = useState("");
  const [summaryRun, setSummaryRun] = useState("");
  const [proofRun, setProofRun] = useState("");
  const [accepted, setAccepted] = useState<Record<string, Set<string>>>({});
  const [manual, setManual] = useState<string | null>(null);
  const [view, setView] = useState<"original" | "refined">("original");
  const [showChanges, setShowChanges] = useState(false);
  const [analysis, setAnalysis] = useState<{ protected: ProtectedItem[]; suggestions: Suggestion[] }>({ protected: [], suggestions: [] });
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [ignored, setIgnored] = useState<Set<string>>(new Set());
  const [issueFocus, setIssueFocus] = useState("");
  const [compareModes, setCompareModes] = useState<Set<RefineMode>>(new Set(["academic", "fluency"]));
  const [summaryStyle, setSummaryStyle] = useState<"paragraph" | "key_points">("key_points");
  const [frozenDraft, setFrozenDraft] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [problems, setProblems] = useState<ProtectedProblem[] | null>(null);
  const [notice, setNotice] = useState<{ text: string; outdated: boolean } | null>(null);
  const [candidateChecks, setCandidateChecks] = useState<Record<string, CandidateCheck>>({});
  const [historyOpen, setHistoryOpen] = useState("");
  const attempt = useRef(0);
  const latest = useRef(project);
  latest.current = project;
  const toolbarRef = useRef<HTMLDivElement>(null);
  const paneRef = useRef<HTMLElement>(null);
  const frozen = useMemo(() => project.refineFrozen ?? [], [project.refineFrozen]);
  const section = project.sections.find(row => row.id === sectionId) ?? sections[0];
  const reviewRuns = review.map(id => runs[id]).filter(Boolean);
  const results = reviewRuns.flatMap(run => resultOf(run).map(result => ({ run: run.id, result })));
  const anyActive = Object.values(runs).some(isActive);
  const [clock, setClock] = useState(Date.now);
  const [progressUnavailable, setProgressUnavailable] = useState(false);
  useEffect(() => {
    if (!anyActive) return;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [anyActive]);

  // Deterministic analysis of the current section (no model): protected items and rule-based proofreading.
  useEffect(() => {
    if (!section || !accountReady) return;
    let stopped = false;
    const timer = window.setTimeout(() => {
      analyzeText(project.id, section.body, frozen).then(value => { if (!stopped) setAnalysis(value); }).catch(() => undefined);
    }, 250);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [project.id, section?.body, section, frozen, accountReady]);

  // Progress for every run started here.
  useEffect(() => {
    const active = Object.values(runs).filter(isActive);
    if (!active.length) return;
    let stopped = false;
    let failures = 0;
    let timer: number;
    async function poll() {
      try {
        const next = await Promise.all(active.map(run => orchestraRun(project.id, run.id, AbortSignal.timeout(8000))));
        if (!stopped) {
          setProgressUnavailable(false);
          setRuns(rows => ({ ...rows, ...Object.fromEntries(next.map(run => [run.id, run])) }));
        }
      } catch {
        if (stopped) return;
        if (++failures >= 3) setProgressUnavailable(true);
        timer = window.setTimeout(poll, Math.min(10000, 1200 * 2 ** Math.min(failures, 4)));
      }
    }
    timer = window.setTimeout(poll, 1200);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [runs, project.id]);

  // Every changed sentence starts accepted; the author can reject any of them.
  useEffect(() => {
    for (const { run, result } of results) {
      const key = `${run}:${result.section_id}`;
      if (result.status === "proposed" && result.segments && !accepted[key]) {
        setAccepted(rows => ({ ...rows, [key]: new Set(result.segments!.filter(row => row.changed).map(row => row.id)) }));
      }
    }
  }, [results, accepted]);

  // A partly accepted suggestion is a new candidate: check it again (deterministic, no model).
  const candidateKey = results.map(({ run, result }) => `${run}:${result.section_id}:${[...(accepted[`${run}:${result.section_id}`] ?? [])].sort().join(",")}`).join("|");
  useEffect(() => {
    if (!accountReady) return;
    let stopped = false;
    const timer = window.setTimeout(() => {
      for (const { run, result } of results) {
        if (result.status !== "proposed" || !changedOf(result)) continue;
        const key = `${run}:${result.section_id}`;
        const keep = accepted[key];
        if (!keep) continue;
        checkCandidate(project.id, { original: result.original ?? "", text: proposalText(result, keep), mode: result.mode, frozen })
          .then(value => { if (!stopped) setCandidateChecks(rows => ({ ...rows, [key]: value })); }).catch(() => undefined);
      }
    }, 300);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [candidateKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // Long manuscripts: one bounded section run at a time; the next starts when the previous one finishes.
  useEffect(() => {
    if (!queue || busy) return;
    const running = queue.order.some(sid => queue.runs[sid] && isActive(runs[queue.runs[sid]]));
    const next = queue.order.find(sid => !queue.runs[sid]);
    if (running || !next) return;
    void act("queue", async () => {
      const value = await start("rewrite", { scope: "section", sectionId: next });
      setRuns(rows => ({ ...rows, [value.id]: value }));
      setQueue(current => current && { ...current, runs: { ...current.runs, [next]: value.id } });
      setReview(rows => [...rows, value.id]);
    });
  }, [queue, runs, busy]); // eslint-disable-line react-hooks/exhaustive-deps

  // Selection toolbar: stay inside the pane, above the selection when there is room, otherwise below it.
  useLayoutEffect(() => {
    if (!toolbar || !toolbarRef.current || !paneRef.current) { setToolbarPlace(null); return; }
    const width = toolbarRef.current.offsetWidth, height = toolbarRef.current.offsetHeight;
    const host = paneRef.current.getBoundingClientRect();
    // The highlighted scope (sentence or paragraph) can be larger than the selection: keep clear of all of it.
    const marks = [...paneRef.current.querySelectorAll(".rf-sel")].flatMap(node => [...node.getClientRects()]);
    const top = marks.length ? Math.min(...marks.map(box => box.top)) - host.top : toolbar.top;
    const bottom = marks.length ? Math.max(...marks.map(box => box.bottom)) - host.top : toolbar.bottom;
    const limit = paneRef.current.clientWidth - width - 8;
    const above = top - height - 8;
    setToolbarPlace({ left: Math.max(8, Math.min(toolbar.x, limit)), top: above >= 4 ? above : bottom + 8 });
  }, [toolbar, scope]);
  useEffect(() => {
    if (!toolbar && !synonyms && !moreOpen) return;
    const close = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") { setToolbar(null); setSynonyms(null); setMoreOpen(false); }
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [toolbar, synonyms, moreOpen]);
  // Leaving the stage gives the navigation back.
  useEffect(() => () => { window.dispatchEvent(new CustomEvent(FOCUS_MODE_EVENT, { detail: false })); }, []);

  const allSuggestions = useMemo(() => {
    const model = resultOf(runs[proofRun]).flatMap(row => row.suggestions ?? []).filter(row => row.origin === "model");
    const rules = analysis.suggestions.map((row, index) => ({ ...row, id: `r${index}` }));
    const merged = [...rules, ...model.filter(row => !rules.some(rule => row.start < rule.end && row.end > rule.start))
      .map((row, index) => ({ ...row, id: `m${index}` }))];
    return merged.filter(row => !ignored.has(`${row.start}:${row.original}`) && section?.body.slice(row.start, row.end) === row.original)
      .sort((a, b) => a.start - b.start);
  }, [analysis.suggestions, runs, proofRun, ignored, section?.body]);

  if (!sections.length) return <section className="rf-empty">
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

  async function start(operation: Operation, settings: StartSettings = {}) {
    const chosenScope = settings.scope ?? scope;
    const target = latest.current.sections.find(row => row.id === (settings.sectionId ?? section.id)) ?? section;
    let range: [number, number] = [0, target.body.length];
    if (settings.range) range = settings.range;
    else if (chosenScope === "sentence" || chosenScope === "paragraph") {
      if (!selection || selection.sectionId !== target.id) throw new Error("selection required");
      range = scopeRange(target.body, chosenScope, selection.start, selection.end);
    }
    if (settings.retry) attempt.current += 1;
    const version = await syncProject(latest.current);
    const chosenMode = settings.mode ?? mode;
    return startOrchestra(project.id, { version, task: "refine_text", section_id: target.id, instructions: "", venue: "article",
      refine: { operation, scope: chosenScope === "manuscript" ? "section" : chosenScope, mode: chosenMode,
        strength: settings.strength ?? strength, frozen, instructions: chosenMode === "custom" ? instructions : "",
        summary_style: summaryStyle, start: range[0], end: range[1], target_start: settings.target?.start ?? 0,
        target_end: settings.target?.end ?? 0, attempt: attempt.current } });
  }

  const requestRewrite = (settings: StartSettings = {}) => act("rewrite", async () => {
    setNotice(null); setManual(null); setCandidateChecks({}); setCompared([]);
    if ((settings.scope ?? scope) === "manuscript") {
      if (settings.retry) attempt.current += 1;
      setReview([]); setQueue({ order: sections.map(row => row.id), runs: {} }); setView("refined");
      return;
    }
    const value = await start("rewrite", settings);
    setQueue(null);
    setRuns(rows => ({ ...rows, [value.id]: value }));
    setReview([value.id]); setView("refined");
  });
  const retrySection = (sid: string, settings: StartSettings = {}) => act("retry", async () => {
    const value = await start("rewrite", { ...settings, scope: queue ? "section" : settings.scope, sectionId: sid, retry: true });
    setRuns(rows => ({ ...rows, [value.id]: value }));
    if (queue && queue.runs[sid]) {
      const old = queue.runs[sid];
      setQueue({ ...queue, runs: { ...queue.runs, [sid]: value.id } });
      setReview(rows => rows.map(id => id === old ? value.id : id));
    } else setReview([value.id]);
  });
  const requestCompare = () => act("compare", async () => {
    const ids: string[] = [];
    for (const each of compareModes) {
      const value = await start("rewrite", { mode: each, scope: scope === "manuscript" ? "section" : scope });
      setRuns(rows => ({ ...rows, [value.id]: value }));
      ids.push(value.id);
    }
    setQueue(null); setReview([ids[0]]); setCompared(ids); setView("refined");
  });
  const cancel = () => act("cancel", async () => {
    for (const run of Object.values(runs).filter(run => isActive(run) && (review.includes(run.id) || compared.includes(run.id)))) {
      const next = await performRunAction(project.id, run.id, "cancel");
      setRuns(rows => ({ ...rows, [next.id]: next }));
    }
    setQueue(current => current && { ...current, order: current.order.filter(sid => current.runs[sid]) });
  });

  function saved(response: { version: number; project: Project }, text: string, outdated = true) {
    adoptServerCopy(response.project, response.version);
    setNotice({ text, outdated });
    // Every open suggestion was made for the previous text: close them all.
    setRuns({}); setReview([]); setQueue(null); setCompared([]); setProofRun(""); setSynonymRun(""); setCandidateChecks({});
    setManual(null); setSelection(null); setSynonyms(null); setChosen(new Set()); setView("original"); setShowChanges(false);
  }

  const approve = () => act("approve", async () => {
    let version = await syncProject(latest.current);
    let applied = 0, recheck = 0, outdated = false;
    let last: { version: number; project: Project } | null = null;
    for (const run of reviewRuns) {
      const changes: RefineChange[] = [];
      let partial = false;
      for (const result of resultOf(run).filter(row => row.status === "proposed" && changedOf(row))) {
        const keep = accepted[`${run.id}:${result.section_id}`] ?? new Set<string>();
        const changed = result.segments!.filter(row => row.changed);
        if (!changed.some(row => keep.has(row.id))) continue;
        partial ||= changed.some(row => !keep.has(row.id));
        changes.push({ section_id: result.section_id, start: result.start, end: result.end, original: result.original ?? "",
          text: proposalText(result, keep) });
      }
      if (!changes.length) continue;
      const response = await applyRefinement(project.id, { version, run_id: run.id, source: partial ? "partial" : "proposal", changes, frozen });
      version = response.version; last = response; applied += changes.length;
      recheck += response.statements_to_verify; outdated ||= response.originality_outdated;
    }
    if (!last) throw new Error("No change is selected.");
    saved(last, `Saved ${applied} section${applied === 1 ? "" : "s"}. The previous version is kept in the history.${recheck
      ? ` ${recheck} reworded statement${recheck === 1 ? "" : "s"} will be verified again.` : ""}`, outdated);
  });
  const reject = () => act("reject", async () => {
    for (const run of reviewRuns.filter(row => row.status === "awaiting_review")) {
      await performRunAction(project.id, run.id, "review", { version: run.project_version, decision: "rejected" }).catch(() => undefined);
    }
    setReview([]); setQueue(null); setCompared([]); setView("original"); setCandidateChecks({});
  });
  const saveManual = (confirm = false) => act("manual", async () => {
    const first = results.find(({ result }) => result.section_id === section.id)?.result;
    const body = section.body;
    const [from, to] = first && body.slice(first.start, first.end) === first.original ? [first.start, first.end] : [0, body.length];
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, run_id: null, source: "manual", frozen,
      changes: [{ section_id: section.id, start: from, end: to, original: body.slice(from, to), text: manual ?? "" }],
      confirm_protected_changes: confirm });
    saved(response, "Your edit is saved. The previous version is kept in the history.", response.originality_outdated);
  });
  const applySynonym = (text: string) => synonyms && act("synonym", async () => {
    const body = section.body;
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, source: "synonym", frozen,
      changes: [{ section_id: section.id, start: synonyms.start, end: synonyms.end, original: body.slice(synonyms.start, synonyms.end), text }] });
    saved(response, `Replaced “${synonyms.word}” with “${text}”.`, response.originality_outdated);
  });
  const moreSynonyms = () => synonyms && act("synonyms", async () => {
    const [from, to] = scopeRange(section.body, "sentence", synonyms.start, synonyms.end);
    const value = await startOrchestra(project.id, { version: await syncProject(latest.current), task: "refine_text", section_id: section.id,
      instructions: "", venue: "article", refine: { operation: "synonyms", scope: "sentence", mode, strength, frozen, start: from, end: to,
        target_start: synonyms.start, target_end: synonyms.end } });
    setRuns(rows => ({ ...rows, [value.id]: value })); setSynonymRun(value.id);
  });
  const acceptSuggestions = (rows: Suggestion[]) => act("suggestions", async () => {
    const fixes = rows.filter(row => row.replacement !== null);
    if (!fixes.length) throw new Error("These suggestions have no automatic correction. Edit the text directly.");
    const version = await syncProject(latest.current);
    const body = section.body;
    const response = await applyRefinement(project.id, { version, source: "suggestions", frozen,
      changes: [{ section_id: section.id, start: 0, end: body.length, original: body, text: applySuggestions(body, 0, body.length, fixes) }] });
    saved(response, `${fixes.length} correction${fixes.length === 1 ? "" : "s"} saved.`, response.originality_outdated);
  });
  const undo = (sid: string) => act("undo", async () => {
    const version = await syncProject(latest.current);
    saved(await restoreSection(project.id, { version, section_id: sid }), "The previous version is restored.", true);
  });
  const freeze = (term: string) => {
    const value = term.trim().replace(/\s+/g, " ").slice(0, 80);
    if (value && !frozen.includes(value) && frozen.length < 40) update({ refineFrozen: [...frozen, value] });
    setFrozenDraft("");
  };
  const toggleFocus = () => { const next = !focus; setFocus(next); window.dispatchEvent(new CustomEvent(FOCUS_MODE_EVENT, { detail: next })); };

  function onSelect(event: MouseEvent<HTMLDivElement>, sid: string) {
    const picked = window.getSelection();
    if (!picked || picked.isCollapsed || !picked.rangeCount) { setToolbar(null); return; }
    const range = picked.getRangeAt(0);
    const container = event.currentTarget;
    if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) return;
    const from = offsetIn(container, range.startContainer, range.startOffset);
    const to = offsetIn(container, range.endContainer, range.endOffset);
    if (to <= from) return;
    setSectionId(sid); setSelection({ sectionId: sid, start: from, end: to }); setSynonyms(null);
    if (scope === "section" || scope === "manuscript") setScope("sentence");
    const box = range.getBoundingClientRect();
    const host = paneRef.current!.getBoundingClientRect();
    setToolbar({ x: box.left - host.left, top: box.top - host.top, bottom: box.bottom - host.top });
  }
  function toolbarKeys(event: KeyboardEvent<HTMLDivElement>) {
    const buttons = [...event.currentTarget.querySelectorAll("button")];
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      buttons[(index + (event.key === "ArrowRight" ? 1 : buttons.length - 1)) % buttons.length]?.focus();
    }
  }
  function findSynonyms() {
    if (!selection) return;
    const word = wordAt(section.body, selection.start, selection.end);
    setToolbar(null);
    if (!word) { setError("Select a single word to find alternatives."); return; }
    const locked = analysis.protected.some(item => protectedRanges(section.body, [item]).some(row => row.start < word.end && row.end > word.start));
    if (locked) { setError(`“${word.word}” is protected research content, so CiteWise does not offer synonyms for it.`); return; }
    setSynonyms({ sectionId: section.id, ...word }); setSynonymRun("");
  }
  function showIssue(row: Suggestion) {
    setView("original"); setIssueFocus(`rf-issue-${row.start}`);
    window.setTimeout(() => document.getElementById(`rf-issue-${row.start}`)?.scrollIntoView({ block: "center", behavior: "smooth" }), 50);
  }

  const originalLayers = (sid: string, body: string): Layer[] => {
    const layers: Layer[] = protectedRanges(body, analysis.protected).map(row => ({ start: row.start, end: row.end,
      className: "rf-lock", title: `${KIND_LABEL[row.item.kind] ?? row.item.kind}: ${row.item.reason}` }));
    if (sid === section.id && drawer === "grammar") layers.push(...allSuggestions.map(row => ({ start: row.start, end: row.end,
      id: `rf-issue-${row.start}`, title: row.explanation,
      className: `${row.severity === "error" ? "rf-err" : "rf-style"}${issueFocus === `rf-issue-${row.start}` ? " rf-focus" : ""}` })));
    if (selection && selection.sectionId === sid) {
      const [from, to] = scope === "sentence" || scope === "paragraph" ? scopeRange(body, scope, selection.start, selection.end)
        : [selection.start, selection.end];
      layers.push({ start: from, end: to, className: "rf-sel" });
    }
    if (synonyms && synonyms.sectionId === sid) layers.push({ start: synonyms.start, end: synonyms.end, className: "rf-target" });
    return layers;
  };

  const shown = scope === "manuscript" ? sections : [section];
  const proposed = results.filter(({ result }) => result.status === "proposed" && changedOf(result));
  const failed = results.filter(({ result }) => result.status === "failed");
  const unchanged = results.filter(({ result }) => result.status === "proposed" && !changedOf(result));
  const activeReview = reviewRuns.filter(isActive);
  const activeRun = activeReview[0];
  const elapsed = activeRun?.created ? Math.max(0, Math.floor((clock - Date.parse(activeRun.created)) / 1000)) : null;
  const phaseLabels: Record<string, string> = {
    preparing: "Preparing selected text…", checking_availability: "Checking AI availability…", waiting_model: "Waiting for the model…",
    generating: "Generating revised text…", checking_grammar: "Checking grammar…",
    verifying: "Verifying scientific information…", preparing_proposal: "Preparing the proposal…",
  };
  const activeLabel = activeRun?.status === "pending"
    ? activeRun.reason === "ollama_unreachable" ? "Waiting for the AI connection to recover…" : "Waiting for the model…"
    : phaseLabels[activeRun?.progress ?? ""] ?? "Preparing selected text…";
  const refinedText = proposed.map(({ run, result }) => proposalText(result, accepted[`${run}:${result.section_id}`] ?? new Set())).join("\n\n");
  const originalText = (proposed.length ? proposed.map(({ result }) => result.original ?? "") : shown.map(row => row.body)).join("\n\n");
  const statsBefore = textStats(originalText);
  const statsAfter = proposed.length ? textStats(refinedText) : null;
  const totals = diffSummary(proposed.flatMap(({ run, result }) => (result.segments ?? [])
    .filter(item => item.changed && accepted[`${run}:${result.section_id}`]?.has(item.id)).flatMap(item => wordDiff(item.before, item.after))));
  const usage = usageOf(reviewRuns);
  const protectedByKind = Object.entries(analysis.protected.reduce<Record<string, ProtectedItem[]>>((groups, item) => {
    (groups[item.kind] ??= []).push(item); return groups; }, {}));
  const sectionEntries = (project.refinements ?? []).filter(row => row.sectionId === section.id);
  const pairs = historyPairs(sectionEntries, project.sectionHistory?.[section.id] ?? [], section.body);
  const historyRows = sectionEntries.map((row, index) => ({ row, pair: pairs[index] })).reverse();
  const canUndo = (project.sectionHistory?.[section.id] ?? []).length > 0;
  const titleOf = (sid: string) => project.sections.find(row => row.id === sid)?.title ?? "Removed section";
  const summary = resultOf(runs[summaryRun])[0];
  const synonymResult = resultOf(runs[synonymRun])[0];
  const checks = proposed.map(({ result }) => result.checks ?? {});
  const writingIntroduced = Object.values(candidateChecks).flatMap(row => row.writing.introduced.filter(item => item.severity === "error"));
  const writingRemaining = checks.flatMap(row => row.writing?.remaining ?? []);
  const protectedLost = Object.values(candidateChecks).flatMap(row => [...row.missing_protected, ...row.new_numbers]);
  const queueRows = queue ? queue.order.map(sid => {
    const run = runs[queue.runs[sid]];
    const result = resultOf(run)[0];
    const state: keyof typeof QUEUE_LABEL = !queue.runs[sid] ? "waiting" : isActive(run) ? "running"
      : run?.status === "failed" || run?.status === "cancelled" || result?.status === "failed" ? "failed"
      : result && changedOf(result) ? "review" : "done";
    return { sid, state };
  }) : [];
  const strengthRow = STRENGTHS.find(row => row.id === strength)!;
  const semanticChecked = checks.length > 0 && checks.every(row => row.semantic?.status === "checked");
  const checkRows = proposed.length ? [
    { label: "Protected information", tone: protectedLost.length ? "bad" : "ok",
      text: protectedLost.length ? `${protectedLost.length} item${protectedLost.length === 1 ? "" : "s"} changed` : "Preserved" },
    { label: "Grammar rules", tone: writingIntroduced.length ? "bad" : writingRemaining.length ? "info" : "ok",
      text: writingIntroduced.length ? `${writingIntroduced.length} new error${writingIntroduced.length === 1 ? "" : "s"}`
        : writingRemaining.length ? `No new errors; ${writingRemaining.length} earlier issue${writingRemaining.length === 1 ? "" : "s"} remain` : "No errors found" },
    { label: "Meaning", tone: semanticChecked ? "ok" : "info",
      text: semanticChecked ? "Consistent (local similarity check)" : "Not assessed (local check unavailable)" },
    { label: "Sources", tone: checks.some(row => row.verification?.status === "deferred") ? "info" : "ok",
      text: checks.some(row => row.verification?.status === "checked") ? "Changed statements verified"
        : checks.some(row => row.verification?.status === "deferred") ? "Re-checked in final verification" : "No cited statements changed" },
  ] : [];

  return <section className={`rf${drawer ? " rf-with-drawer" : ""}`} aria-label="Refine and polish">
    <header className="rf-bar">
      <div className="rf-bar-row">
        <select className="rf-section" aria-label="Section" value={scope === "manuscript" ? "__all" : section.id} onChange={event => {
          if (event.target.value === "__all") setScope("manuscript");
          else { setSectionId(event.target.value); if (scope === "manuscript") setScope("section"); }
          setSelection(null); setSynonyms(null);
        }}>
          <option value="__all">Whole manuscript ({sections.length} sections)</option>
          {sections.map(row => <option key={row.id} value={row.id}>{row.title || "Untitled section"}</option>)}
        </select>
        <div className="rf-seg" role="radiogroup" aria-label="Scope">
          {(["section", "paragraph", "sentence"] as Scope[]).map(item => <button key={item} type="button" role="radio"
            aria-checked={scope === item} disabled={scope === "manuscript" && item !== "section"} onClick={() => setScope(item)}>
            {item[0].toUpperCase() + item.slice(1)}</button>)}
        </div>
        <span className="rf-divider" aria-hidden="true" />
        <div className="rf-modes" role="radiogroup" aria-label="Mode">
          {PRIMARY_MODES.map(id => <button key={id} type="button" role="radio" aria-checked={mode === id}
            title={REFINE_MODES.find(row => row.id === id)!.hint} onClick={() => setMode(id)}>{modeLabel(id)}</button>)}
          <div className="rf-more">
            <button type="button" aria-haspopup="menu" aria-expanded={moreOpen} className={PRIMARY_MODES.includes(mode) ? "" : "on"}
              onClick={() => setMoreOpen(value => !value)}>{PRIMARY_MODES.includes(mode) ? "More modes" : modeLabel(mode)} ▾</button>
            {moreOpen && <div className="rf-menu" role="menu">
              {REFINE_MODES.filter(row => !PRIMARY_MODES.includes(row.id)).map(row => <button key={row.id} type="button" role="menuitemradio"
                aria-checked={mode === row.id} onClick={() => { setMode(row.id); setMoreOpen(false); }}>
                <strong>{row.label}{BETA_MODES.includes(row.id) && <span className="rf-pill">Beta</span>}</strong><small>{row.hint}</small></button>)}
            </div>}
          </div>
        </div>
        {mode !== "grammar" && <label className="rf-strength" title={strengthRow.hint}>
          <span>Strength</span>
          <input type="range" min={0} max={4} step={1} value={STRENGTHS.findIndex(row => row.id === strength)} aria-valuetext={strengthRow.label}
            onChange={event => setStrength(STRENGTHS[Number(event.target.value)].id)} />
          <strong>{strengthRow.label}</strong>
        </label>}
        <button className="rf-primary" type="button" disabled={!accountReady || !!busy || anyActive || (mode === "custom" && !instructions.trim())}
          onClick={() => void requestRewrite()}>{busy === "rewrite" ? "Starting…" : scope === "manuscript" ? "Refine manuscript" : "Refine"}</button>
      </div>
      <div className="rf-bar-row rf-tools" role="toolbar" aria-label="Writing tools">
        <button type="button" className="rf-tool rf-lock-btn" aria-pressed={drawer === "protected"} onClick={() => setDrawer(drawer === "protected" ? null : "protected")}>
          <span aria-hidden="true">🔒</span>Protected terms <b>{analysis.protected.length}</b></button>
        {DRAWERS.map(item => <button key={item.id} type="button" className="rf-tool" aria-pressed={drawer === item.id}
          onClick={() => setDrawer(drawer === item.id ? null : item.id)}><span aria-hidden="true">{item.glyph}</span>{item.label}
          {item.id === "grammar" && allSuggestions.length > 0 && <b>{allSuggestions.length}</b>}</button>)}
        <button type="button" className="rf-tool rf-focus-btn" aria-pressed={focus} onClick={toggleFocus}
          title="Collapse the navigation to give the editors more room"><span aria-hidden="true">⤢</span>{focus ? "Exit focus" : "Focus"}</button>
      </div>
      {mode === "custom" && <input className="rf-custom" maxLength={600} value={instructions} aria-label="Custom instruction"
        placeholder="Your instruction, for example: use British spelling and shorter sentences" onChange={event => setInstructions(event.target.value)} />}
    </header>

    {error && <div role="alert" className="rf-alert">{error}
      {problems && <ul>{problems.map(row => <li key={row.section_id}>{titleOf(row.section_id)}:{" "}
        {[...row.missing_protected.map(text => `“${text}” would be changed or removed`), ...row.new_numbers.map(text => `new number ${text}`)].join("; ")}</li>)}</ul>}
      {problems && manual !== null && <button type="button" className="studio-button secondary" onClick={() => void saveManual(true)}>Save anyway as my own edit</button>}
    </div>}
    {notice && <div role="status" className="rf-notice"><p><strong>{notice.text}</strong>
      {notice.outdated && " The originality report no longer matches this text."} Rewording is not proof of originality.</p>
      <button type="button" className="studio-button" onClick={onOriginality}>Continue to Originality Check</button></div>}

    {queue && <div className="rf-queue" role="status" aria-label="Manuscript progress">
      <strong>Refining section by section</strong>
      <span>{queueRows.filter(row => row.state === "review" || row.state === "done").length} of {queueRows.length} finished ·{" "}
        {queueRows.filter(row => row.state === "review").length} to review · {queueRows.filter(row => row.state === "waiting").length} waiting ·{" "}
        {queueRows.filter(row => row.state === "failed").length} failed</span>
      <ol>{queueRows.map(row => <li key={row.sid} className={`q-${row.state}`}>{titleOf(row.sid)} <em>{QUEUE_LABEL[row.state]}</em>
        {row.state === "failed" && <button type="button" onClick={() => void retrySection(row.sid)}>Retry</button>}</li>)}</ol>
    </div>}

    <div className="rf-switch" role="tablist" aria-label="Pane">
      {(["original", "refined"] as const).map(item => <button key={item} type="button" role="tab" aria-selected={view === item}
        onClick={() => setView(item)}>{item === "original" ? "Original" : "Refined"}</button>)}
    </div>

    <div className="rf-editors" data-view={view}>
      <article className="rf-pane rf-original" aria-label="Original text" ref={paneRef}>
        <header><h3>Original</h3><span>{statsBefore.words} words</span></header>
        {shown.map(row => <div key={row.id} className="rf-block">
          {shown.length > 1 && <h4>{row.title}</h4>}
          <div className="rf-text" data-section={row.id} onMouseUp={event => onSelect(event, row.id)}>{decorate(row.body, originalLayers(row.id, row.body))}</div>
        </div>)}
        {toolbar && selection && <div ref={toolbarRef} className="rf-pop-toolbar" role="toolbar" aria-label="Selected text"
          onKeyDown={toolbarKeys} style={toolbarPlace ?? { visibility: "hidden", left: 0, top: 0 }}>
          {QUICK.map(item => <button key={item.label} type="button" disabled={!accountReady || anyActive} onClick={() => {
            setToolbar(null); if (item.mode) setMode(item.mode); if (item.strength) setStrength(item.strength);
            void requestRewrite({ scope: scope === "paragraph" ? "paragraph" : "sentence", mode: item.mode, strength: item.strength });
          }}>{item.label}</button>)}
          <button type="button" onClick={findSynonyms}>Find synonyms</button>
          <button type="button" onClick={() => { freeze(section.body.slice(selection.start, selection.end)); setToolbar(null); }}>Freeze term</button>
        </div>}
        {synonyms && (() => {
          const [from, to] = scopeRange(section.body, "sentence", synonyms.start, synonyms.end);
          const sentence = section.body.slice(from, to);
          const preview = (text: string) => <>{sentence.slice(0, synonyms.start - from)}<mark>{text}</mark>{sentence.slice(synonyms.end - from)}</>;
          const local = localSynonyms(synonyms.word);
          const model = synonymResult?.status === "proposed" ? synonymResult.alternatives ?? [] : [];
          return <div className="rf-popover" role="dialog" aria-label={`Alternatives for ${synonyms.word}`}>
            <header><strong>Alternatives for “{synonyms.word}”</strong><button type="button" aria-label="Close" onClick={() => setSynonyms(null)}>×</button></header>
            <p className="rf-muted">Common academic alternatives · no AI · check the preview</p>
            {local.length ? <ul className="rf-syn">{local.map(text => <li key={text}><button type="button" disabled={!!busy} onClick={() => void applySynonym(text)}>
              <strong>{text}</strong><span>{preview(text)}</span></button></li>)}</ul>
              : <p className="rf-muted">No common alternative is listed for this word.</p>}
            {model.length > 0 && <><p className="rf-muted">For this sentence · writing model, checked for grammar</p>
              <ul className="rf-syn">{model.map(row => <li key={row.text}><button type="button" disabled={!!busy} onClick={() => void applySynonym(row.text)}>
                <strong>{row.text}</strong><span>{preview(row.text)}</span>{row.note && <small>{row.note}</small>}</button></li>)}</ul></>}
            {synonymResult?.status === "proposed" && !model.length && <p className="rf-muted">The writing model found no alternative that keeps this sentence grammatical.</p>}
            {synonymResult?.status === "failed" && <p className="rf-muted">{synonymResult.failures?.[0]?.message}</p>}
            {!synonymRun ? <button type="button" className="rf-link" disabled={!accountReady || !!busy} onClick={() => void moreSynonyms()}>
              Suggest alternatives for this sentence (uses AI)</button>
              : isActive(runs[synonymRun]) && <p role="status" className="rf-muted"><span className="studio-spinner" aria-hidden="true" /> Finding alternatives…</p>}
          </div>;
        })()}
      </article>

      <article className="rf-pane rf-refined" aria-label="Refined text">
        <header>
          <h3>Refined {proposed.length > 0 && <span className="rf-badge">not saved</span>}</h3>
          {compared.length > 1 && <div className="rf-tabs" role="tablist" aria-label="Compared modes">
            {compared.map(id => { const first = resultOf(runs[id])[0];
              return <button key={id} type="button" role="tab" aria-selected={review[0] === id} onClick={() => setReview([id])}>
                {modeLabel(first?.mode) || "…"}{isActive(runs[id]) ? " …" : first?.status === "failed" ? " ✕" : ""}</button>; })}
          </div>}
          {proposed.length > 0 && <label className="rf-toggle"><input type="checkbox" checked={showChanges} onChange={event => setShowChanges(event.target.checked)} />
            Show changes</label>}
        </header>

        {!reviewRuns.length && !queue && manual === null && <div className="rf-empty-pane">
          <p>Choose a mode and press <strong>Refine</strong>, or select text on the left for quick actions.</p>
          <p className="rf-muted">Citations, numbers, names, equations and quotations stay locked.</p>
          <button type="button" className="rf-link" onClick={() => { setManual(section.body); setView("refined"); }}>Edit manually instead</button>
        </div>}
        {(activeReview.length > 0 || (queue && queueRows.some(row => row.state === "waiting"))) && <div role="status" className="rf-progress">
          {!progressUnavailable && <span className="studio-spinner" aria-hidden="true" />}
          <span>{progressUnavailable ? "Connection lost while checking job status. Your original text is unchanged." : activeLabel}
            {elapsed !== null && Number.isFinite(elapsed) ? ` (${elapsed}s elapsed)` : ""}</span>
          <button type="button" className="rf-link" onClick={() => void cancel()}>Cancel</button></div>}
        {reviewRuns.filter(run => run.status === "failed" || run.status === "cancelled").map(run => <div key={run.id} className="rf-failed" role="status">
          <strong>{run.status === "cancelled" ? "Cancelled." : "The writing model could not complete this request."}</strong>
          <p>{run.status === "failed" && ["ollama_unreachable", "ollama_capacity", "ollama_queue_timeout", "ollama_preflight_required"].includes(run.reason ?? "")
            ? "The AI writing service is temporarily unavailable. Your original manuscript is safely saved. Please try again when the connection is restored."
            : "Your original text is unchanged."}</p>
          <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy}
            onClick={() => void act("retry", async () => {
              const resumed = await performRunAction(project.id, run.id, "retry");
              setRuns(rows => ({ ...rows, [resumed.id]: resumed }));
            })}>Try again</button></div>
        </div>)}

        {failed.map(({ run, result }) => {
          const lower = STRENGTHS[Math.max(0, STRENGTHS.findIndex(row => row.id === result.strength) - 1)].id;
          return <div key={`${run}:${result.section_id}`} className="rf-failed" role="status">
            <strong>Not offered: this suggestion did not pass the checks{results.length > 1 ? ` (${result.section_title})` : ""}.</strong>
            <p className="rf-muted">Your manuscript is unchanged.</p>
            {(result.failures ?? []).slice(0, 6).map((failure, index) => {
              const segment = result.segments?.find(row => row.id === failure.segment);
              return <div key={index} className="rf-fail-item">
                <p className="rf-fail-why"><b>{failure.message}</b>{failure.detail && <> Affected: <code>{failure.detail}</code></>}</p>
                {segment && <dl>
                  <div><dt>Original</dt><dd>{segment.before}</dd></div>
                  <div className="rejected"><dt>Rejected</dt><dd>{segment.after || "(sentence removed)"}</dd></div>
                </dl>}
                {failure.evidence?.quote && <blockquote>{failure.evidence.quote}<small>Source passage{failure.evidence.locator ? `, page ${failure.evidence.locator}` : ""}</small></blockquote>}
                <p className="rf-advice">{failureAdvice(failure.code)}</p>
              </div>;
            })}
            <div className="rf-actions">
              <button type="button" className="studio-button" disabled={!accountReady || !!busy}
                onClick={() => void retrySection(result.section_id, { mode: result.mode, strength: result.strength, scope: result.scope as Scope, range: [result.start, result.end] })}>Try again</button>
              <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy || result.strength === "minimal"}
                onClick={() => { setStrength(lower); void retrySection(result.section_id, { mode: result.mode, strength: lower, scope: result.scope as Scope, range: [result.start, result.end] }); }}>
                Lower strength</button>
              <button type="button" className="studio-button secondary" onClick={() => { setSectionId(result.section_id); setManual(result.original ?? ""); }}>Edit manually</button>
            </div>
          </div>;
        })}
        {unchanged.length > 0 && !proposed.length && !failed.length && !activeReview.length && !queue && <div className="rf-empty-pane" role="status">
          {["expand", "shorten", "simplify"].includes(unchanged[0].result.mode)
            ? <p><strong>The writing model returned the text unchanged.</strong> {modeLabel(unchanged[0].result.mode)} should change it,
              so this request did not succeed. Try again, raise the strength, or edit the text yourself.</p>
            : <p><strong>No changes were proposed.</strong> The writing model kept the text as it is for the{" "}
              {modeLabel(unchanged[0].result.mode).toLowerCase()} mode. That is not a quality judgement: read the text yourself.</p>}
          {!!unchanged[0].result.checks?.writing?.remaining?.length && <p className="rf-muted">The grammar check found issues already in the text: see Grammar.</p>}
          <div className="rf-actions">
            <button type="button" className="studio-button" disabled={!accountReady || !!busy || anyActive}
              onClick={() => void retrySection(unchanged[0].result.section_id, { mode: unchanged[0].result.mode, strength: unchanged[0].result.strength,
                scope: unchanged[0].result.scope as Scope, range: [unchanged[0].result.start, unchanged[0].result.end] })}>Try again</button>
            <button type="button" className="studio-button secondary" onClick={() => void reject()}>Close</button></div>
        </div>}

        {manual !== null && <div className="rf-manual">
          <textarea aria-label="Your edit" value={manual} rows={14} onChange={event => setManual(event.target.value)} />
          <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy} onClick={() => void saveManual()}>
            {busy === "manual" ? "Saving…" : "Save my edit"}</button>
            <button type="button" className="studio-button secondary" onClick={() => setManual(null)}>Discard edit</button></div>
        </div>}

        {manual === null && proposed.map(({ run, result }) => {
          const key = `${run}:${result.section_id}`;
          const keep = accepted[key] ?? new Set<string>();
          const original = result.original ?? "";
          return <div key={key} className="rf-block">
            {proposed.length > 1 && <h4>{result.section_title}</h4>}
            <div className="rf-text">
              {original.slice(0, (result.segments![0]?.start ?? result.start) - result.start)}
              {result.segments!.map((segment, index) => {
                const gap = original.slice(segment.end - result.start, (result.segments![index + 1]?.start ?? result.end) - result.start);
                if (!segment.changed) return <span key={segment.id}>{segment.before}{gap}</span>;
                const on = keep.has(segment.id);
                return <span key={segment.id}><span className={`rf-change${on ? "" : " off"}`}>
                  {showChanges && on ? diffNodes(segment.before, segment.after) : on ? segment.after : segment.before}
                  <span className="rf-decide">
                    <button type="button" aria-pressed={on} title="Use the refined sentence" aria-label="Use the refined sentence"
                      onClick={() => setAccepted(rows => ({ ...rows, [key]: new Set(keep).add(segment.id) }))}>✓</button>
                    <button type="button" aria-pressed={!on} title="Keep the original sentence" aria-label="Keep the original sentence"
                      onClick={() => setAccepted(rows => { const next = new Set(keep); next.delete(segment.id); return { ...rows, [key]: next }; })}>✕</button>
                  </span></span>{gap}</span>;
              })}
            </div>
          </div>;
        })}

        {manual === null && proposed.length > 0 && <footer className="rf-sticky">
          <ul className="rf-checks" aria-label="Checks">
            {checkRows.map(row => <li key={row.label} className={row.tone}><span>{row.label}</span>{row.text}</li>)}
            <li className="review"><span>Your review</span>Required: automatic checks cannot judge word choice in context</li>
          </ul>
          <div className="rf-actions">
            <button type="button" className="studio-button" disabled={!accountReady || !!busy || writingIntroduced.length > 0 || protectedLost.length > 0}
              onClick={() => void approve()}>{busy === "approve" ? "Saving…" : "Approve and save"}</button>
            <button type="button" className="studio-button secondary" disabled={!!busy} onClick={() => void reject()}>Reject</button>
            <button type="button" className="studio-button secondary" onClick={() => { setSectionId(proposed[0].result.section_id); setManual(refinedText); }}>Edit manually</button>
            <button type="button" className="studio-button secondary" onClick={() => void navigator.clipboard?.writeText(refinedText)}>Copy</button>
            <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy || anyActive}
              onClick={() => void (queue ? requestRewrite({ scope: "manuscript", retry: true })
                : retrySection(proposed[0].result.section_id, { mode: proposed[0].result.mode, strength: proposed[0].result.strength,
                  scope: proposed[0].result.scope as Scope, range: [proposed[0].result.start, proposed[0].result.end] }))}>Another version</button>
            <span className="rf-muted rf-totals">{totals.modified} changed · {totals.added} added · {totals.removed} removed words
              {usage.calls ? ` · ${usage.calls} model call${usage.calls === 1 ? "" : "s"}`
                : proposed.every(({ result }) => result.mode === "grammar") ? " · Quick Grammar Check, offline" : " · no new model calls"}</span>
          </div>
        </footer>}
      </article>
    </div>

    {drawer && <aside className="rf-drawer" aria-label={drawer === "protected" ? "Protected terms" : DRAWERS.find(row => row.id === drawer)!.label}>
      <header><h3>{drawer === "protected" ? "Protected terms" : DRAWERS.find(row => row.id === drawer)!.label}</h3>
        <button type="button" aria-label="Close panel" onClick={() => setDrawer(null)}>×</button></header>

      {drawer === "protected" && <>
        <p className="rf-muted">Always locked, whether or not this panel is open. Every suggestion is checked against them before it is offered.</p>
        {protectedByKind.map(([kind, items]) => <section key={kind} className="rf-group">
          <h4>{KIND_LABEL[kind] ?? kind} <span>{items.length}</span></h4>
          <p className="rf-muted">{items[0].reason}</p>
          <div className="rf-chips">{items.slice(0, 40).map(item => <span key={item.text} className={`rf-term kind-${kind}`}>{item.text}
            {kind === "frozen" && <button type="button" aria-label={`Unfreeze ${item.text}`}
              onClick={() => update({ refineFrozen: frozen.filter(term => term !== item.text) })}>×</button>}</span>)}</div>
        </section>)}
        <form className="rf-freeze" onSubmit={event => { event.preventDefault(); freeze(frozenDraft); }}>
          <input aria-label="Term to freeze" placeholder="Freeze a term…" maxLength={80} value={frozenDraft} onChange={event => setFrozenDraft(event.target.value)} />
          <button type="submit" className="studio-button secondary" disabled={!frozenDraft.trim()}>Freeze</button>
        </form>
        <p className="rf-muted">Or select words in the original text and choose Freeze term.</p>
      </>}

      {drawer === "grammar" && <>
        <p className="rf-muted">{section.title}. Rule checks run instantly without AI; select an issue to find it in the text.</p>
        {(["error", "suggestion"] as const).map(severity => {
          const rows = allSuggestions.filter(row => row.severity === severity);
          return rows.length > 0 && <section key={severity} className="rf-group">
            <h4>{severity === "error" ? "Errors" : "Style suggestions (optional)"} <span>{rows.length}</span></h4>
            {rows.map(row => <div key={row.id} className={`rf-issue ${severity}${issueFocus === `rf-issue-${row.start}` ? " focused" : ""}`}>
              <button type="button" className="rf-issue-text" onClick={() => showIssue(row)}>
                <del>{row.original.trim() || "␣"}</del>{row.replacement !== null && <> → <ins>{row.replacement.trim() || "(remove)"}</ins></>}
                <small>{row.explanation}</small></button>
              <div className="rf-issue-actions">
                {row.replacement !== null && <input type="checkbox" aria-label="Select this correction" checked={chosen.has(row.id!)}
                  onChange={() => setChosen(set => { const next = new Set(set); if (next.has(row.id!)) next.delete(row.id!); else next.add(row.id!); return next; })} />}
                {row.replacement !== null && <button type="button" disabled={!!busy} onClick={() => void acceptSuggestions([row])}>Accept</button>}
                <button type="button" onClick={() => setIgnored(set => new Set(set).add(`${row.start}:${row.original}`))}>Ignore</button>
                {row.origin === "model" && <span className="rf-pill">AI</span>}
              </div>
            </div>)}
          </section>;
        })}
        {!allSuggestions.length && <p className="rf-muted">No issues found in this section.</p>}
        <div className="rf-actions">
          <button type="button" className="studio-button" disabled={!chosen.size || !!busy}
            onClick={() => void acceptSuggestions(allSuggestions.filter(row => chosen.has(row.id!)))}>Accept selected ({chosen.size})</button>
          <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy || isActive(runs[proofRun])}
            onClick={() => void act("proofread", async () => { const value = await start("proofread", { scope: "section" });
              setRuns(rows => ({ ...rows, [value.id]: value })); setProofRun(value.id); })}>
            {isActive(runs[proofRun]) ? "Checking…" : "Deep Grammar Check (uses AI)"}</button>
        </div>
      </>}

      {drawer === "summary" && <>
        <p className="rf-muted">Summarizes the {scope === "sentence" || scope === "paragraph" ? "selection" : "section"} without adding claims. It never replaces your text.</p>
        <div className="rf-seg" role="radiogroup" aria-label="Summary style">
          {(["key_points", "paragraph"] as const).map(item => <button key={item} type="button" role="radio" aria-checked={summaryStyle === item}
            onClick={() => setSummaryStyle(item)}>{item === "key_points" ? "Key points" : "Paragraph"}</button>)}</div>
        <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy || isActive(runs[summaryRun])}
          onClick={() => void act("summarize", async () => { const value = await start("summarize", { scope: scope === "manuscript" ? "section" : scope });
            setRuns(rows => ({ ...rows, [value.id]: value })); setSummaryRun(value.id); })}>
          {isActive(runs[summaryRun]) ? "Summarizing…" : "Summarize (uses AI)"}</button></div>
        {summary?.status === "proposed" && <div className="rf-summary">
          {summary.summary && <p>{summary.summary}</p>}
          {!!summary.points?.length && <ul>{summary.points.map(point => <li key={point}>{point}</li>)}</ul>}
          <button type="button" className="rf-link" onClick={() => void navigator.clipboard?.writeText(
            [summary.summary, ...(summary.points ?? []).map(point => `• ${point}`)].filter(Boolean).join("\n"))}>Copy summary</button>
        </div>}
        {summary?.status === "failed" && <p className="rf-alert">{summary.failures?.[0]?.message} No summary is shown.</p>}
      </>}

      {drawer === "compare" && <>
        <p className="rf-muted">Choose two or three modes. AI-assisted modes can generate and verify a proposal. Grammar Only checks local rules.</p>
        <div className="rf-chips">{REFINE_MODES.map(row => <button key={row.id} type="button" className="rf-term-btn" aria-pressed={compareModes.has(row.id)}
          onClick={() => setCompareModes(rows => { const next = new Set(rows); if (next.has(row.id)) next.delete(row.id); else if (next.size < 3) next.add(row.id); return next; })}>
          {row.label}</button>)}</div>
        <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy || anyActive || compareModes.size < 2}
          onClick={() => void requestCompare()}>{busy === "compare" ? "Starting…" : `Compare ${compareModes.size} modes`}</button></div>
        {compared.length > 0 && <ul className="rf-usage">{compared.map(id => { const first = resultOf(runs[id])[0]; const each = usageOf([runs[id]]);
          return <li key={id}><strong>{modeLabel(first?.mode) || "Pending"}</strong><span>{isActive(runs[id]) ? "running" : first?.status ?? runs[id]?.status}</span>
            <span>{each.calls} call{each.calls === 1 ? "" : "s"}</span></li>; })}</ul>}
      </>}

      {drawer === "history" && <>
        <p className="rf-muted">{section.title}. Each approved change keeps the previous version; Undo restores its text.</p>
        {!historyRows.length && <p className="rf-muted">No refinements of this section yet.</p>}
        <ol className="rf-history">{historyRows.map(({ row, pair }, index) => <li key={row.id} className={row.status}>
          <div><strong>{OPERATION_LABEL[row.source] ?? row.source}{row.mode ? ` · ${modeLabel(row.mode)}` : ""}</strong>
            <small>{new Date(row.created).toLocaleString()} · {row.wordsBefore} → {row.wordsAfter} words{row.status === "restored" ? " · restored" : ""}</small></div>
          <div className="rf-actions">
            {pair.before !== null && pair.after !== null && <button type="button" className="rf-link" onClick={() => setHistoryOpen(historyOpen === row.id ? "" : row.id)}>
              {historyOpen === row.id ? "Hide comparison" : "Compare before and after"}</button>}
            {index === 0 && row.status === "applied" && canUndo && <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy}
              onClick={() => void undo(section.id)}>Undo</button>}
          </div>
          {historyOpen === row.id && pair.before !== null && pair.after !== null && <p className="rf-history-diff">{diffNodes(pair.before, pair.after)}</p>}
        </li>)}</ol>
      </>}

      {drawer === "stats" && <>
        <dl className="rf-stats">
          <div><dt>Words</dt><dd>{statsBefore.words}{statsAfter && <> → {statsAfter.words} <em>({statsAfter.words - statsBefore.words >= 0 ? "+" : ""}{statsAfter.words - statsBefore.words})</em></>}</dd></div>
          <div><dt>Characters</dt><dd>{statsBefore.characters}{statsAfter && <> → {statsAfter.characters}</>}</dd></div>
          <div><dt>Sentences</dt><dd>{statsBefore.sentences}{statsAfter && <> → {statsAfter.sentences}</>}</dd></div>
          <div><dt>Paragraphs</dt><dd>{statsBefore.paragraphs}{statsAfter && <> → {statsAfter.paragraphs}</>}</dd></div>
          <div><dt>Average sentence</dt><dd>{statsBefore.averageSentence}{statsAfter && <> → {statsAfter.averageSentence}</>} words</dd></div>
          <div><dt>Sentences over 35 words</dt><dd>{statsBefore.longSentences}{statsAfter && <> → {statsAfter.longSentences}</>}</dd></div>
          <div><dt>Reading ease (Flesch)</dt><dd>{statsBefore.readingEase ?? "–"}{statsAfter && <> → {statsAfter.readingEase ?? "–"}</>}
            <small>{readingLabel(statsAfter?.readingEase ?? statsBefore.readingEase)}</small></dd></div>
        </dl>
        {statsBefore.repeated.length > 0 && <><h4>Frequently repeated words</h4>
          <div className="rf-chips">{statsBefore.repeated.map(row => <span key={row.word} className="rf-term">{row.word} ×{row.count}</span>)}</div></>}
        <h4>Writing recommendations</h4>
        <ul>
          {statsBefore.longSentences > 0 && <li>Review long sentences for separate findings, qualifications, or steps that would read more clearly on their own.</li>}
          {statsBefore.repeated.length > 0 && <li>Check frequently repeated words and sentence openings. Keep scientific terms consistent where precision matters.</li>}
          {allSuggestions.length > 0 && <li>Open Grammar to review the flagged wording, punctuation, and spacing.</li>}
          {(project.claims ?? []).some(claim => claim.sectionId === section.id && ["Unsupported", "Partially supported", "Not checked"].includes(claim.status)) &&
            <li>Review flagged statements in Plagiarism &amp; Originality before treating them as established findings.</li>}
          <li>Check that each transition explains how the next sentence follows and that vague terms refer to specific methods or findings.</li>
        </ul>
        <p className="rf-muted">These writing patterns do not establish who wrote the text.</p>
      </>}
    </aside>}
  </section>;
}
