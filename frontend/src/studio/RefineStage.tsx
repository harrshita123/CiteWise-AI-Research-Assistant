import { serverTime } from "../utils/serverTime";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { FOCUS_MODE_EVENT } from "../components/WorkspaceLayout";
import "../styles/refine.css";
import type { Project } from "./model";
import { orchestraRun, orchestraRuns, performRunAction, startOrchestra, type OrchestraRun } from "./orchestraApi";
import { isActive } from "./runSync";
import { wordDiff } from "./sectionEditing";
import {
  MORE_MODES, OPERATION_LABEL, OUTCOME_TEXT, PRIMARY_MODES, REFINE_MODES, STRENGTHS, autoScope, diffSummary, failureAdvice,
  hashText, historyPairs, localSynonyms, modeLabel, outcomeOf, plainReason, proposalText, protectedRanges, readableDiff, readingLabel, restoredRequest,
  requestKey, scopeLabel, textStats, wordAt, type AutoScope, type ProtectedItem, type RefineMode, type RefineResult, type Strength,
  type Suggestion,
} from "./refine";
import {
  ProtectedContentError, analyzeText, applyRefinement, checkCandidate, restoreSection, type CandidateCheck, type ProtectedProblem,
} from "./refineApi";

type Props = {
  project: Project; update: (patch: Partial<Project>) => void; accountReady: boolean; syncProject: (project: Project) => Promise<number>;
  adoptServerCopy: (project: Project, version: number) => void; onWrite: (sectionId?: string) => void; onOriginality: () => void;
};
type Tool = "paraphrase" | "grammar" | "summarize";
type Panel = "protected" | "compare" | "history" | "stats";
/** One request and the exact context it was made for. A proposal is shown only for its own context. */
type Request = { key: string; runId: string; tool: Tool; mode: RefineMode; sectionId: string; start: number; end: number; attempt: number };
type Layer = { start: number; end: number; className: string; title?: string; id?: string };
type Grammar = { status: "checking" | "done" | "failed"; start: number; text: string; rows: Suggestion[]; ms?: number };
type Draft = { base: string; text: string; source: "manual" | "suggestions" };

const TOOLS: { id: Tool; label: string; hint: string }[] = [
  { id: "paraphrase", label: "Paraphrase", hint: "Rewrite in a chosen style" },
  { id: "grammar", label: "Grammar", hint: "Find and fix errors" },
  { id: "summarize", label: "Summarize", hint: "Condense without replacing your text" },
];
const KIND_LABEL: Record<string, string> = { citation: "Citations", doi: "DOIs", link: "Links", number: "Numerical values",
  statistic: "Statistics", name: "Algorithms and model names", source: "Databases and registries", term: "Technical terms",
  equation: "Equations", figure_table: "Figure and table references", quotation: "Quotations", study: "Study identifiers",
  method: "Methods", literal: "Protected text", frozen: "Kept by you" };
const PHASES: Record<string, string> = {
  preparing: "Preparing your text…", checking_availability: "Waiting for the AI service…", waiting_model: "Waiting for the AI service…",
  generating: "Improving your writing…", checking_grammar: "Checking grammar…", verifying: "Checking research information…",
  preparing_proposal: "Preparing your review…",
};
const UNAVAILABLE = ["ollama_unreachable", "ollama_capacity", "ollama_queue_timeout", "ollama_preflight_required", "ollama_timeout",
  "transport_disabled", "ollama_model_not_installed"];
const START_ERRORS: Record<string, string> = {
  "selection required": "Select some text, or clear the selection to work on the whole section.",
  "refinement scope too long": "This is too long to improve at once. Select a paragraph or a few sentences.",
  "summary scope too long": "This is too long to summarize at once. Select a part of the section.",
};
const TITLES: Record<Panel, string> = { protected: "Protected research information", compare: "Compare writing styles",
  history: "Revision history", stats: "Writing statistics" };
const ELIGIBLE = (title: string, body: string) => body.trim() && !/^references?$|^bibliography$/i.test(title.trim());
const DRAFT_STORE = (projectId: string) => `citewise-refine-drafts:${projectId}`;

function decorate(text: string, layers: Layer[]): ReactNode[] {
  const cuts = new Set([0, text.length]);
  for (const layer of layers) { cuts.add(Math.max(0, layer.start)); cuts.add(Math.min(text.length, layer.end)); }
  const points = [...cuts].sort((a, b) => a - b);
  const out: ReactNode[] = [];
  for (let index = 0; index < points.length - 1; index++) {
    const [from, to] = [points[index], points[index + 1]];
    if (from === to) continue;
    const active = layers.filter(layer => layer.start < to && layer.end > from);
    const anchor = active.find(layer => layer.id && layer.start === from)?.id;
    out.push(active.length ? <span key={from} id={anchor} className={active.map(layer => layer.className).join(" ")}
      title={active.map(layer => layer.title).filter(Boolean).join(" · ") || undefined}>{text.slice(from, to)}</span> : text.slice(from, to));
  }
  return out;
}

const resultOf = (run?: OrchestraRun) => (run?.artifacts ?? []).filter(row => row.role === "polish")
  .map(row => row.data as unknown as RefineResult);
const callsOf = (run?: OrchestraRun) => (run?.artifacts ?? []).reduce((sum, row) => sum + (row.usage?.dispatch_count ?? 0), 0);
const diffNodes = (before: string, after: string) => readableDiff(wordDiff(before, after)).map((part, at) => part.kind === "same" ? part.text
  : <span key={at} className={part.kind === "added" ? "rf-ins" : `rf-del${part.gap ? " gap" : ""}`}>{part.text}</span>);
const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;

/** Refine & Polish: improve wording section by section. Research values, names and citations stay protected, and nothing
 * changes in the manuscript until the author accepts it. */
export default function RefineStage({ project, update, accountReady, syncProject, adoptServerCopy, onWrite, onOriginality }: Props) {
  const sections = project.sections.filter(row => ELIGIBLE(row.title, row.body));
  const [sectionId, setSectionId] = useState(sections[0]?.id ?? "");
  const section = project.sections.find(row => row.id === sectionId && ELIGIBLE(row.title, row.body)) ?? sections[0];
  const [drafts, setDrafts] = useState<Record<string, Draft>>(() => {
    try { return JSON.parse(sessionStorage.getItem(DRAFT_STORE(project.id)) ?? "{}") as Record<string, Draft>; } catch { return {}; }
  });
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null);
  const [tool, setTool] = useState<Tool>("paraphrase");
  const [mode, setMode] = useState<RefineMode>("academic");
  const [strength, setStrength] = useState<Strength>("balanced");
  const [instructions, setInstructions] = useState("");
  const [requests, setRequests] = useState<Record<string, Request>>({});
  const [runs, setRuns] = useState<Record<string, OrchestraRun>>({});
  const [accepted, setAccepted] = useState<Record<string, Set<string>>>({});
  const [editing, setEditing] = useState<{ key: string; text: string; original: string; start: number; end: number } | null>(null);
  const [editCheck, setEditCheck] = useState<CandidateCheck | null>(null);
  const [showChanges, setShowChanges] = useState(true);
  const [details, setDetails] = useState(false);
  const [grammar, setGrammar] = useState<Grammar | null>(null);
  const [ignored, setIgnored] = useState<Set<string>>(new Set());
  const [undoStack, setUndoStack] = useState<string[]>([]);
  const [summaryStyle, setSummaryStyle] = useState<"paragraph" | "key_points" | "key_findings">("key_points");
  const [protectedItems, setProtectedItems] = useState<ProtectedItem[]>([]);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const [help, setHelp] = useState(false);
  const [synonyms, setSynonyms] = useState<{ start: number; end: number; word: string; runId?: string } | null>(null);
  const [compareModes, setCompareModes] = useState<Set<RefineMode>>(new Set(["academic", "standard"]));
  const [queue, setQueue] = useState<{ order: string[]; mode: RefineMode; runs: Record<string, string> } | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [problems, setProblems] = useState<ProtectedProblem[] | null>(null);
  const [notice, setNotice] = useState<{ text: string; sectionId: string; outdated: boolean } | null>(null);
  const [historyOpen, setHistoryOpen] = useState("");
  const [toolbarAt, setToolbarAt] = useState<{ left: number; top: number } | null>(null);
  const [toolbarUsed, setToolbarUsed] = useState(false);  // hidden after one of its actions, until the selection changes
  const toolbarRef = useRef<HTMLDivElement>(null);
  const [clock, setClock] = useState(Date.now);
  const [progressLost, setProgressLost] = useState(false);
  const attempts = useRef<Record<string, number>>({});
  const grammarSeq = useRef(0);
  const latest = useRef(project);
  latest.current = project;
  const editorRef = useRef<HTMLTextAreaElement>(null);
  const backdropRef = useRef<HTMLDivElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const frozen = useMemo(() => project.refineFrozen ?? [], [project.refineFrozen]);

  const body = section?.body ?? "";
  const stored = section ? drafts[section.id] : undefined;
  const draftStale = !!stored && stored.base !== hashText(body);
  const draft = stored && !draftStale ? stored.text : body;
  const dirty = draft !== body;
  const scope: AutoScope = autoScope(draft, selection);
  const key = section ? requestKey(section.id, draft, scope, tool, tool === "paraphrase" ? mode : tool === "summarize" ? `summarize:${summaryStyle}` : tool) : "";
  const request = requests[key];
  const run = request ? runs[request.runId] : undefined;
  const result = resultOf(run)[0];
  const running = !!run && isActive(run);
  const anyActive = Object.values(runs).some(isActive);

  // Reopening the project shows proposals that were waiting for review (or still running) from the saved runs,
  // instead of offering to generate them again. Read-only: nothing is started here.
  useEffect(() => {
    if (!accountReady) return;
    const controller = new AbortController();
    void orchestraRuns(project.id, controller.signal).then(async stored => {
      const pending = stored.filter(row => row.task === "refine_text" && ["awaiting_review", "running", "queued"].includes(row.status));
      const full = await Promise.all(pending.slice(0, 24).map(row => orchestraRun(project.id, row.id, controller.signal).catch(() => null)));
      const restored = full.flatMap(row => {
        const request = row ? restoredRequest(row, latest.current.sections) : null;
        return row && request ? [{ run: row, request }] : [];
      });
      if (!restored.length || controller.signal.aborted) return;
      setRuns(rows => ({ ...Object.fromEntries(restored.map(item => [item.run.id, item.run])), ...rows }));
      setRequests(rows => ({ ...Object.fromEntries(restored.map(item => [item.request.key, item.request as Request])), ...rows }));
    }).catch(() => { /* restoring is best effort; the author can still improve the section */ });
    return () => controller.abort();
  }, [accountReady, project.id]);

  // Unsaved edits survive section switches, stage changes and a reload in this tab.
  useEffect(() => {
    try { sessionStorage.setItem(DRAFT_STORE(project.id), JSON.stringify(drafts)); } catch { /* storage unavailable */ }
  }, [drafts, project.id]);
  useEffect(() => {
    if (!Object.values(drafts).length) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [drafts]);
  useEffect(() => () => { window.dispatchEvent(new CustomEvent(FOCUS_MODE_EVENT, { detail: false })); }, []);
  useEffect(() => {
    if (!anyActive) return;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [anyActive]);

  // Protected research content of the saved section (no model).
  useEffect(() => {
    if (!section || !accountReady) return;
    let stopped = false;
    const timer = window.setTimeout(() => {
      analyzeText(project.id, section.body, frozen).then(value => { if (!stopped) setProtectedItems(value.protected); }).catch(() => undefined);
    }, 250);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [project.id, section, frozen, accountReady]);

  // Progress of every run started here; polling stops once a run settles, and a lost connection is reported, not spun.
  useEffect(() => {
    const active = Object.values(runs).filter(isActive);
    if (!active.length) return;
    let stopped = false;
    let failures = 0;
    let timer: number;
    async function poll() {
      try {
        const next = await Promise.all(active.map(row => orchestraRun(project.id, row.id, AbortSignal.timeout(8000))));
        if (!stopped) { setProgressLost(false); setRuns(rows => ({ ...rows, ...Object.fromEntries(next.map(row => [row.id, row])) })); }
      } catch {
        if (stopped) return;
        if (++failures >= 3) setProgressLost(true);
        timer = window.setTimeout(poll, Math.min(10000, 1200 * 2 ** Math.min(failures, 4)));
      }
    }
    timer = window.setTimeout(poll, 1200);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [runs, project.id]);

  // Every changed sentence of a new proposal starts accepted; the author can keep any original sentence.
  useEffect(() => {
    for (const each of Object.values(requests)) {
      const data = resultOf(runs[each.runId])[0];
      if (data?.status === "proposed" && data.segments && !accepted[each.runId]) {
        setAccepted(rows => ({ ...rows, [each.runId]: new Set(data.segments!.filter(row => row.changed).map(row => row.id)) }));
      }
    }
  }, [requests, runs, accepted]);

  // The author's own edit of a proposal is checked again without a model before it can be saved.
  useEffect(() => {
    if (!editing || !accountReady) { setEditCheck(null); return; }
    let stopped = false;
    const timer = window.setTimeout(() => {
      checkCandidate(project.id, { original: editing.original, text: editing.text, mode: tool === "paraphrase" ? mode : "standard", frozen })
        .then(value => { if (!stopped) setEditCheck(value); }).catch(() => undefined);
    }, 400);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [editing, project.id, frozen, accountReady, mode, tool]);

  // Whole manuscript: one section at a time with the chosen style; each result waits in its own section.
  useEffect(() => {
    if (!queue || busy) return;
    const runningNow = queue.order.some(sid => queue.runs[sid] && isActive(runs[queue.runs[sid]]));
    const next = queue.order.find(sid => !queue.runs[sid]);
    if (runningNow || !next) return;
    const target = latest.current.sections.find(row => row.id === next);
    if (!target) return;
    void act("queue", async () => {
      const id = await startRewrite(target.id, target.body, autoScope(target.body, null), queue.mode, 0);
      setQueue(current => current && { ...current, runs: { ...current.runs, [next]: id } });
    });
  }, [queue, runs, busy]); // eslint-disable-line react-hooks/exhaustive-deps

  // Selection toolbar: placed above the selected text inside the editor, or below it when there is no room.
  useLayoutEffect(() => {
    if (!selection || !wrapRef.current || !backdropRef.current) { setToolbarAt(null); return; }
    const marks = [...backdropRef.current.querySelectorAll(".rf-selmark")].flatMap(node => [...node.getClientRects()]);
    if (!marks.length) { setToolbarAt(null); return; }
    const host = wrapRef.current.getBoundingClientRect();
    const top = Math.min(...marks.map(box => box.top)) - host.top;
    const bottom = Math.max(...marks.map(box => box.bottom)) - host.top;
    const width = toolbarRef.current?.offsetWidth ?? 0, height = toolbarRef.current?.offsetHeight ?? 44;
    const left = Math.max(8, Math.min(marks[0].left - host.left, host.width - width - 8));
    setToolbarAt({ left, top: top - height - 6 >= 0 ? top - height - 6 : bottom + 8 });
  }, [selection, draft, toolbarUsed]);

  const grammarRows = useMemo(() => {
    if (!grammar || grammar.status !== "done") return [];
    return grammar.rows.filter(row => !ignored.has(`${row.start}:${row.original}`) && draft.slice(row.start, row.end) === row.original);
  }, [grammar, ignored, draft]);
  const grammarStale = !!grammar && grammar.status === "done" && draft.slice(grammar.start, grammar.start + grammar.text.length) !== grammar.text;

  if (!sections.length || !section) return <section className="rf-empty">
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
        setError(/temporarily unavailable|Local AI is unavailable|model access is disabled/i.test(message)
          ? "The AI writing service is temporarily unavailable. Your manuscript is safe. You can still edit your text and use Quick Grammar Check."
          : (START_ERRORS[message] ?? message) + (/unchanged\.$/.test(message) ? "" : " Your text is unchanged."));
      }
    } finally { setBusy(""); }
  }

  async function startRewrite(sid: string, text: string, range: AutoScope, chosenMode: RefineMode, attempt: number) {
    const version = await syncProject(latest.current);
    const value = await startOrchestra(project.id, { version, task: "refine_text", section_id: sid, instructions: "", venue: "article",
      refine: { operation: "rewrite", scope: range.kind === "section" ? "section" : "paragraph", mode: chosenMode, strength, frozen,
        instructions: chosenMode === "custom" ? instructions : "", summary_style: summaryStyle, start: range.start, end: range.end,
        target_start: 0, target_end: 0, attempt } });
    const id = requestKey(sid, text, range, "paraphrase", chosenMode);
    attempts.current[id] = attempt;
    setRuns(rows => ({ ...rows, [value.id]: value }));
    setRequests(rows => ({ ...rows, [id]: { key: id, runId: value.id, tool: "paraphrase", mode: chosenMode, sectionId: sid,
      start: range.start, end: range.end, attempt } }));
    return value.id;
  }

  const improve = (again = false, chosenMode: RefineMode = mode, range: AutoScope = scope) => act("improve", async () => {
    if (dirty) throw new Error("Save or discard your edits first, so the improvement is based on the saved text.");
    if (chosenMode === "custom" && !instructions.trim()) throw new Error("Write your instruction under More options first.");
    const id = requestKey(section.id, draft, range, "paraphrase", chosenMode);
    setEditing(null); setNotice(null); setDetails(false);
    await startRewrite(section.id, draft, range, chosenMode, again ? (attempts.current[id] ?? 0) + 1 : attempts.current[id] ?? 0);
  });

  const startOperation = (operation: "proofread" | "summarize", target: Tool) => act(operation, async () => {
    if (dirty) throw new Error("Save or discard your edits first.");
    const version = await syncProject(latest.current);
    const value = await startOrchestra(project.id, { version, task: "refine_text", section_id: section.id, instructions: "", venue: "article",
      refine: { operation, scope: scope.kind === "section" ? "section" : "paragraph", mode, strength, frozen, instructions: "",
        summary_style: summaryStyle, start: scope.start, end: scope.end, target_start: 0, target_end: 0, attempt: 0 } });
    setRuns(rows => ({ ...rows, [value.id]: value }));
    setRequests(rows => ({ ...rows, [key]: { key, runId: value.id, tool: target, mode, sectionId: section.id, start: scope.start, end: scope.end, attempt: 0 } }));
  });

  function saved(response: { version: number; project: Project }, text: string, outdated = true) {
    adoptServerCopy(response.project, response.version);
    setNotice({ text, sectionId: section.id, outdated });
    setDrafts(rows => { const next = { ...rows }; delete next[section.id]; return next; });
    setEditing(null); setSelection(null); setSynonyms(null); setGrammar(null); setUndoStack([]); setIgnored(new Set());
  }
  const setDraft = (text: string, source: Draft["source"] = "manual") => setDrafts(rows => {
    if (text === body) { const next = { ...rows }; delete next[section.id]; return next; }
    const previous = rows[section.id];
    return { ...rows, [section.id]: { base: hashText(body), text, source: previous && previous.source === "manual" ? "manual" : source } };
  });
  const saveDraft = (confirm = false) => act("save", async () => {
    const version = await syncProject(latest.current);
    const source = confirm ? "manual" : stored?.source ?? "manual";
    const response = await applyRefinement(project.id, { version, run_id: null, source, frozen,
      changes: [{ section_id: section.id, start: 0, end: body.length, original: body, text: draft }], confirm_protected_changes: confirm });
    saved(response, "Your changes are saved. The previous version is kept in the history.", response.originality_outdated);
  });
  const discardDraft = () => { setDraft(body); setGrammar(null); setUndoStack([]); };

  const accept = () => act("accept", async () => {
    if (!result || !request) return;
    const keep = accepted[request.runId] ?? new Set<string>();
    if (!(result.segments ?? []).some(row => row.changed && keep.has(row.id))) throw new Error("No change is selected.");
    const partial = (result.segments ?? []).some(row => row.changed && !keep.has(row.id));
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, run_id: request.runId, source: partial ? "partial" : "proposal", frozen,
      changes: [{ section_id: result.section_id, start: result.start, end: result.end, original: result.original ?? "", text: proposalText(result, keep) }] });
    const unchecked = ["unavailable", "timeout"].includes(result.checks?.semantic?.status ?? "");
    saved(response, `Changes saved to ${section.title}. The previous version is kept in the history.${response.statements_to_verify
      ? ` ${plural(response.statements_to_verify, "reworded statement")} will be verified again.` : ""}${unchecked
      ? " Accepted by you without the automatic meaning check; this is not a verification." : ""}`, response.originality_outdated);
  });
  const saveEdit = (confirm = false) => editing && act("edit", async () => {
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, run_id: null, source: "manual", frozen, confirm_protected_changes: confirm,
      changes: [{ section_id: section.id, start: editing.start, end: editing.end, original: editing.original, text: editing.text }] });
    saved(response, "Your edit is saved. The previous version is kept in the history.", response.originality_outdated);
  });
  const reject = () => act("reject", async () => {
    if (run?.status === "awaiting_review") {
      await performRunAction(project.id, run.id, "review", { version: run.project_version, decision: "rejected" }).catch(() => undefined);
    }
    setRequests(rows => { const next = { ...rows }; delete next[key]; return next; });
    setEditing(null);
  });
  const cancel = () => act("cancel", async () => {
    for (const each of Object.values(runs).filter(isActive)) {
      const next = await performRunAction(project.id, each.id, "cancel");
      setRuns(rows => ({ ...rows, [next.id]: next }));
    }
    setQueue(null);
  });
  const undo = (sid: string) => act("undo", async () => {
    const version = await syncProject(latest.current);
    const response = await restoreSection(project.id, { version, section_id: sid });
    adoptServerCopy(response.project, response.version);
    setNotice({ text: "The previous version is restored.", sectionId: sid, outdated: true });
    setGrammar(null); setSelection(null);
  });
  const freeze = (term: string) => {
    const value = term.trim().replace(/\s+/g, " ").slice(0, 80);
    if (value && !frozen.includes(value) && frozen.length < 40) update({ refineFrozen: [...frozen, value] });
  };

  // Quick Grammar Check: offline rules on the editor text, so it works while the AI service is unavailable.
  function checkGrammar(text = draft, range = scope) {
    const id = ++grammarSeq.current;
    const piece = text.slice(range.start, range.end);
    const began = performance.now();
    setGrammar({ status: "checking", start: range.start, text: piece, rows: [] });
    analyzeText(project.id, piece, frozen).then(value => {
      if (id !== grammarSeq.current) return;  // a newer check, or another section, replaced this one
      setGrammar({ status: "done", start: range.start, text: piece, ms: Math.round(performance.now() - began),
        rows: value.suggestions.map((row, index) => ({ ...row, id: `g${index}`, start: row.start + range.start, end: row.end + range.start })) });
    }).catch(() => { if (id === grammarSeq.current) setGrammar({ status: "failed", start: range.start, text: piece, rows: [] }); });
  }
  function applyCorrections(rows: Suggestion[]) {
    const fixes = rows.filter(row => row.replacement !== null).sort((a, b) => b.start - a.start);
    if (!fixes.length) return;
    let text = draft;
    let last = Infinity;
    for (const row of fixes) {
      if (row.end > last || text.slice(row.start, row.end) !== row.original) continue;
      text = text.slice(0, row.start) + row.replacement + text.slice(row.end);
      last = row.start;
    }
    const delta = text.length - draft.length;
    setUndoStack(stack => [...stack, draft]);
    setDraft(text, "suggestions");
    if (selection) setSelection({ start: selection.start, end: selection.end + delta });
    checkGrammar(text, { ...scope, end: scope.end + delta });
  }
  function undoCorrection() {
    const previous = undoStack[undoStack.length - 1];
    if (previous === undefined) return;
    setUndoStack(stack => stack.slice(0, -1));
    setDraft(previous);
    setSelection(null);
    checkGrammar(previous, autoScope(previous, null));
  }
  const deepRun = tool === "grammar" ? run : undefined;
  const deepRows = (resultOf(deepRun)[0]?.suggestions ?? []).filter(row => row.origin === "model" && draft.slice(row.start, row.end) === row.original
    && !grammarRows.some(rule => row.start < rule.end && row.end > rule.start) && !ignored.has(`${row.start}:${row.original}`));
  const allGrammar = [...grammarRows, ...deepRows].sort((a, b) => a.start - b.start);

  function changeSection(sid: string) {
    setSectionId(sid); setSelection(null); setSynonyms(null); setGrammar(null); setEditing(null); setUndoStack([]);
    setIgnored(new Set()); setError(""); setDetails(false); grammarSeq.current++;
  }
  function changeTool(next: Tool) {
    setTool(next); setEditing(null); setError(""); setDetails(false);
    if (next === "grammar") checkGrammar();
  }
  function onEditorSelect() {
    const editor = editorRef.current;
    if (!editor) return;
    const [start, end] = [editor.selectionStart, editor.selectionEnd];
    const next = end > start && draft.slice(start, end).trim() ? { start, end } : null;
    if (next?.start !== selection?.start || next?.end !== selection?.end) setToolbarUsed(false);
    setSelection(next);
    setSynonyms(null);
  }
  function findSynonyms() {
    if (!selection) return;
    const word = wordAt(draft, selection.start, selection.end);
    if (!word) { setError("Select a single word to find alternatives."); return; }
    const locked = protectedRanges(draft, protectedItems).some(row => row.start < word.end && row.end > word.start);
    if (locked) { setError(`“${word.word}” is protected research content, so CiteWise does not offer synonyms for it.`); return; }
    setSynonyms({ ...word });
  }
  const moreSynonyms = () => synonyms && act("synonyms", async () => {
    if (dirty) throw new Error("Save or discard your edits first.");
    const sentence = autoScope(draft, { start: synonyms.start, end: synonyms.end });
    const version = await syncProject(latest.current);
    const value = await startOrchestra(project.id, { version, task: "refine_text", section_id: section.id, instructions: "", venue: "article",
      refine: { operation: "synonyms", scope: "sentence", mode, strength, frozen, start: sentence.start, end: sentence.end,
        target_start: synonyms.start, target_end: synonyms.end } });
    setRuns(rows => ({ ...rows, [value.id]: value })); setSynonyms({ ...synonyms, runId: value.id });
  });
  const applySynonym = (text: string) => synonyms && act("synonym", async () => {
    const version = await syncProject(latest.current);
    const response = await applyRefinement(project.id, { version, source: "synonym", frozen,
      changes: [{ section_id: section.id, start: synonyms.start, end: synonyms.end, original: body.slice(synonyms.start, synonyms.end), text }] });
    saved(response, `Replaced “${synonyms.word}” with “${text}”.`, response.originality_outdated);
  });

  // Highlights drawn behind the editor: the scope of the next request and grammar findings.
  const layers: Layer[] = [];
  if (selection) layers.push({ start: scope.start, end: scope.end, className: "rf-scope" },
    { start: selection.start, end: selection.end, className: "rf-selmark" });
  if (tool === "grammar" && !grammarStale) layers.push(...allGrammar.map(row => ({ start: row.start, end: row.end, title: row.explanation,
    className: row.replacement === null ? "rf-style" : "rf-err", id: `rf-issue-${row.start}` })));
  if (synonyms) layers.push({ start: synonyms.start, end: synonyms.end, className: "rf-target" });

  const keep = request ? accepted[request.runId] ?? new Set<string>() : new Set<string>();
  const outcome = result && tool === "paraphrase" ? outcomeOf(result) : null;
  const resultCurrent = !!result && body.slice(result.start, result.end) === (result.original ?? "");
  const refinedText = result && outcome && outcome !== "refused" ? proposalText(result, keep) : "";
  const totals = result?.segments ? diffSummary(result.segments.filter(row => row.changed && keep.has(row.id)).flatMap(row => wordDiff(row.before, row.after))) : null;
  const elapsed = run?.created ? Math.max(0, Math.floor((clock - serverTime(run.created)) / 1000)) : null;
  const phase = run?.status === "pending" ? (run.reason === "ollama_unreachable" ? "Waiting for the AI service to reconnect…" : "Waiting for the AI service…")
    : PHASES[run?.progress ?? ""] ?? "Preparing your text…";
  const runFailed = !!run && (run.status === "failed" || run.status === "cancelled");
  const summary = tool === "summarize" ? result : undefined;
  const synonymRun = synonyms?.runId ? runs[synonyms.runId] : undefined;
  const synonymResult = resultOf(synonymRun)[0];
  const sectionEntries = (project.refinements ?? []).filter(row => row.sectionId === section.id);
  const pairs = historyPairs(sectionEntries, project.sectionHistory?.[section.id] ?? [], body);
  const historyRows = sectionEntries.map((row, index) => ({ row, pair: pairs[index] })).reverse();
  const canUndo = (project.sectionHistory?.[section.id] ?? []).length > 0;
  const protectedByKind = Object.entries(protectedItems.reduce<Record<string, ProtectedItem[]>>((groups, item) => {
    (groups[item.kind] ??= []).push(item); return groups; }, {}));
  const statsBefore = textStats(result && refinedText ? result.original ?? "" : draft.slice(scope.start, scope.end));
  const statsAfter = refinedText ? textStats(refinedText) : null;
  const index = sections.findIndex(row => row.id === section.id);
  const refinedSections = new Set((project.refinements ?? []).filter(row => row.status === "applied").map(row => row.sectionId));
  const resultFor = (row: Request) => resultOf(runs[row.runId])[0];
  const pendingSections = new Set(Object.values(requests).filter(row => row.tool === "paraphrase" && resultFor(row)?.status === "proposed"
    && (resultFor(row)?.segments ?? []).some(seg => seg.changed)).map(row => row.sectionId));
  const attention = new Set(Object.values(requests).filter(row => { const data = resultFor(row);
    return data && (data.status === "failed" || data.partial); }).map(row => row.sectionId));
  const statusOf = (sid: string) => drafts[sid] ? "unsaved edits" : pendingSections.has(sid) ? "changes to review"
    : attention.has(sid) ? "needs attention" : refinedSections.has(sid) ? "reviewed" : "";
  const appliedCount = (project.refinements ?? []).filter(row => row.status === "applied").length;
  const verb = tool === "grammar" ? "Checking" : tool === "summarize" ? "Summarizing" : "Improving";
  const firstFailure = result?.failures?.[0];
  const failedSegment = result?.segments?.find(row => row.id === firstFailure?.segment);
  const correctionCount = allGrammar.filter(row => row.replacement !== null).length;

  return <section className={`rf${panel ? " rf-with-drawer" : ""}`} aria-label="Refine and polish">
    <header className="rf-head">
      <div className="rf-head-title">
        <h2>Refine & Polish</h2>
        <p>Improve wording section by section. Research values, names and citations stay protected, and nothing changes until you accept it.</p>
      </div>
      <div className="rf-head-row">
        <label className="rf-field"><span>Section</span>
          <select className="rf-section" value={section.id} onChange={event => changeSection(event.target.value)}>
            {sections.map(row => <option key={row.id} value={row.id}>{row.title || "Untitled section"}{statusOf(row.id) ? ` — ${statusOf(row.id)}` : ""}</option>)}
          </select></label>
        <span className={`rf-saved${dirty ? " unsaved" : ""}`} role="status">{dirty ? "Unsaved edits" : "Saved"}</span>
        <button type="button" className="rf-protect" aria-pressed={panel === "protected"} onClick={() => setPanel(panel === "protected" ? null : "protected")}>
          <span aria-hidden="true">🔒</span> Research information protected <u>View details</u></button>
        <button type="button" className="rf-link rf-help-btn" aria-expanded={help} onClick={() => setHelp(value => !value)}>Help</button>
      </div>
      {help && <ol className="rf-help">
        <li>Choose a section. Select text to work on part of it, or leave nothing selected to work on the whole section.</li>
        <li>Choose Paraphrase, Grammar or Summarize. For Paraphrase, pick a writing style and press Improve Writing.</li>
        <li>Review the improved text: keep or undo each sentence, or edit it yourself. Nothing is saved until you accept.</li>
        <li>Move to the next section, then continue to the Originality Check.</li>
      </ol>}
    </header>

    <div className="rf-toolbar" role="toolbar" aria-label="Writing tools">
      <div className="rf-tools" role="tablist" aria-label="Tool">
        {TOOLS.map(item => <button key={item.id} type="button" role="tab" aria-selected={tool === item.id} title={item.hint}
          onClick={() => changeTool(item.id)}>{item.label}</button>)}
      </div>
      {tool === "paraphrase" && <div className="rf-modes" role="radiogroup" aria-label="Writing style">
        {PRIMARY_MODES.map(id => <button key={id} type="button" role="radio" aria-checked={mode === id}
          title={REFINE_MODES.find(row => row.id === id)!.hint} onClick={() => { setMode(id); setError(""); setDetails(false); setEditing(null); }}>
          {modeLabel(id)}</button>)}
        {MORE_MODES.includes(mode) && <button type="button" role="radio" aria-checked="true">{modeLabel(mode)}</button>}
      </div>}
      <div className="rf-more">
        <button type="button" className="rf-link" aria-expanded={moreOpen} onClick={() => setMoreOpen(value => !value)}>More options ▾</button>
        {moreOpen && <div className="rf-menu" role="dialog" aria-label="More options">
          {tool === "paraphrase" && <>
            <label className="rf-strength" title={STRENGTHS.find(row => row.id === strength)!.hint}><span>Strength</span>
              <input type="range" min={0} max={4} step={1} value={STRENGTHS.findIndex(row => row.id === strength)}
                aria-valuetext={STRENGTHS.find(row => row.id === strength)!.label}
                onChange={event => setStrength(STRENGTHS[Number(event.target.value)].id)} />
              <strong>{STRENGTHS.find(row => row.id === strength)!.label}</strong></label>
            <div className="rf-menu-row">{MORE_MODES.map(id => <button key={id} type="button" aria-pressed={mode === id}
              onClick={() => setMode(id)}>{modeLabel(id)} <span className="rf-pill">Beta</span></button>)}</div>
            {mode === "custom" && <input className="rf-custom" maxLength={600} value={instructions} aria-label="Custom instruction"
              placeholder="Your instruction, for example: use British spelling" onChange={event => setInstructions(event.target.value)} />}
          </>}
          <button type="button" onClick={() => { setPanel("compare"); setMoreOpen(false); }}>Compare writing styles</button>
          <button type="button" onClick={() => { setPanel("history"); setMoreOpen(false); }}>Revision history</button>
          <button type="button" onClick={() => { setPanel("stats"); setMoreOpen(false); }}>Writing statistics</button>
          <button type="button" disabled={!accountReady || anyActive || !!Object.keys(drafts).length} onClick={() => {
            setMoreOpen(false); setQueue({ order: sections.map(row => row.id), mode, runs: {} }); }}>
            Improve the whole manuscript ({plural(sections.length, "section")}, one at a time, {modeLabel(mode)})</button>
        </div>}
      </div>
    </div>

    {error && <div role="alert" className="rf-alert">{error}
      {problems && <ul>{problems.map(row => <li key={row.section_id}>
        {[...row.missing_protected.map(text => `“${text}” would be changed or removed`), ...row.new_numbers.map(text => `new number ${text}`)].join("; ")}</li>)}</ul>}
      {problems && (editing || dirty) && <button type="button" className="studio-button secondary"
        onClick={() => void (editing ? saveEdit(true) : saveDraft(true))}>Save anyway as my own edit</button>}
    </div>}
    {notice && notice.sectionId === section.id && <div role="status" className="rf-notice"><p><strong>{notice.text}</strong>
      {notice.outdated && " The previous originality report no longer matches this text."}</p>
      <div className="rf-actions">
        {canUndo && <button type="button" className="studio-button secondary" disabled={!!busy} onClick={() => void undo(section.id)}>Undo</button>}
        <button type="button" className="rf-link" onClick={() => setNotice(null)}>Dismiss</button></div></div>}
    {draftStale && <div role="status" className="rf-notice"><p>An unsaved edit of this section was made on an older version and was not restored.</p>
      <div className="rf-actions"><button type="button" className="studio-button secondary"
        onClick={() => setDrafts(rows => ({ ...rows, [section.id]: { ...rows[section.id], base: hashText(body) } }))}>Restore it anyway</button>
        <button type="button" className="rf-link" onClick={() => setDrafts(rows => { const next = { ...rows }; delete next[section.id]; return next; })}>Discard it</button></div></div>}
    {queue && <div className="rf-queue" role="status" aria-label="Manuscript progress">
      <strong>Improving the whole manuscript ({modeLabel(queue.mode)})</strong>
      <ol>{queue.order.map(sid => { const each = runs[queue.runs[sid]]; const data = resultOf(each)[0];
        const label = !queue.runs[sid] ? "waiting" : isActive(each) ? "improving…" : !data ? "failed" : data.status === "failed" ? "needs attention"
          : (data.segments ?? []).some(row => row.changed) ? "ready for review" : "no change needed";
        return <li key={sid}><button type="button" className="rf-link" onClick={() => { changeSection(sid); setTool("paraphrase"); setMode(queue.mode); }}>
          {sections.find(row => row.id === sid)?.title}</button> <em>{label}</em></li>; })}</ol>
      {queue.order.some(sid => !queue.runs[sid] || isActive(runs[queue.runs[sid]])) ? <button type="button" className="rf-link" onClick={() => void cancel()}>Stop</button>
        : <button type="button" className="rf-link" onClick={() => setQueue(null)}>Close</button>}
    </div>}

    <div className="rf-editors">
      <article className="rf-pane rf-original" aria-label="Your text">
        <header><h3>Your text</h3><span className="rf-scope-label">{scopeLabel(verb, section.title, scope)}</span></header>
        <div className="rf-editor" ref={wrapRef}>
          <div className="rf-backdrop" ref={backdropRef} aria-hidden="true">{decorate(draft, layers)}{"\n"}</div>
          <textarea ref={editorRef} className="rf-input" aria-label={`${section.title} text, editable`} value={draft} spellCheck={false}
            onChange={event => { setDraft(event.target.value); setSelection(null); }} onSelect={onEditorSelect}
            onScroll={event => { if (backdropRef.current) backdropRef.current.scrollTop = event.currentTarget.scrollTop; }}
            onKeyDown={event => { if (event.key === "Escape") { setSelection(null);
              event.currentTarget.setSelectionRange(event.currentTarget.selectionEnd, event.currentTarget.selectionEnd); } }} />
          {selection && !toolbarUsed && <div ref={toolbarRef} className="rf-pop-toolbar" role="toolbar" aria-label="Selected text"
            style={toolbarAt ?? { visibility: "hidden", left: 0, top: 0 }} onMouseDown={event => event.preventDefault()}
            onClickCapture={() => window.setTimeout(() => setToolbarUsed(true), 0)}>
            <button type="button" disabled={!accountReady || anyActive || dirty} onClick={() => { setTool("paraphrase"); void improve(false); }}>Paraphrase</button>
            <button type="button" onClick={() => { setTool("grammar"); checkGrammar(); }}>Fix Grammar</button>
            <button type="button" disabled={!accountReady || anyActive || dirty} onClick={() => { setTool("paraphrase"); setMode("academic"); void improve(false, "academic"); }}>Make Academic</button>
            <button type="button" disabled={!accountReady || anyActive || dirty} onClick={() => { setTool("paraphrase"); setMode("simplify"); void improve(false, "simplify"); }}>Simplify</button>
            <button type="button" disabled={!accountReady || anyActive || dirty} onClick={() => { setTool("paraphrase"); setMode("shorten"); void improve(false, "shorten"); }}>Shorten</button>
            <button type="button" onClick={findSynonyms}>Find Synonyms</button>
            <button type="button" onClick={() => { freeze(draft.slice(selection.start, selection.end)); setSelection(null); }}>Keep This Term</button>
          </div>}
        </div>
        {synonyms && <div className="rf-popover" role="dialog" aria-label={`Alternatives for ${synonyms.word}`}>
          <header><strong>Alternatives for “{synonyms.word}”</strong><button type="button" aria-label="Close" onClick={() => setSynonyms(null)}>×</button></header>
          {(() => {
            const sentenceRange = autoScope(draft, synonyms);
            const [from, to] = sentenceRange.kind === "section" ? [0, draft.length] : [sentenceRange.start, sentenceRange.end];
            const sentence = draft.slice(from, to);
            const preview = (text: string) => <>{sentence.slice(0, synonyms.start - from)}<mark>{text}</mark>{sentence.slice(synonyms.end - from)}</>;
            const local = localSynonyms(synonyms.word);
            const model = synonymResult?.status === "proposed" ? synonymResult.alternatives ?? [] : [];
            return <>
              {local.length ? <><p className="rf-muted">Common academic alternatives, shown in your sentence</p>
                <ul className="rf-syn">{local.map(text => <li key={text}><button type="button" disabled={!!busy || dirty} onClick={() => void applySynonym(text)}>
                  <strong>{text}</strong><span>{preview(text)}</span></button></li>)}</ul></> : <p className="rf-muted">No common alternative is listed for this word.</p>}
              {model.length > 0 && <><p className="rf-muted">Suggested for this sentence by the AI, checked for grammar</p>
                <ul className="rf-syn">{model.map(row => <li key={row.text}><button type="button" disabled={!!busy || dirty} onClick={() => void applySynonym(row.text)}>
                  <strong>{row.text}</strong><span>{preview(row.text)}</span>{row.note && <small>{row.note}</small>}</button></li>)}</ul></>}
              {synonymResult?.status === "proposed" && !model.length && <p className="rf-muted">No suitable alternative keeps this sentence grammatical and precise.</p>}
              {synonymRun && isActive(synonymRun) ? <p role="status" className="rf-muted"><span className="studio-spinner" aria-hidden="true" /> Finding alternatives…</p>
                : !synonymRun && <button type="button" className="rf-link" disabled={!accountReady || !!busy || dirty} onClick={() => void moreSynonyms()}>
                  Suggest alternatives for this sentence (uses AI)</button>}
            </>;
          })()}
        </div>}
        {dirty && <footer className="rf-pane-foot">
          <span>{stored?.source === "suggestions" ? "Grammar corrections are not saved yet." : "You have edits that are not saved yet."}</span>
          <div className="rf-actions">
            <button type="button" className="studio-button" disabled={!accountReady || !!busy} onClick={() => void saveDraft()}>{busy === "save" ? "Saving…" : "Save Changes"}</button>
            <button type="button" className="studio-button secondary" disabled={!!busy} onClick={discardDraft}>Discard</button></div>
        </footer>}
      </article>

      <article className="rf-pane rf-refined" aria-label={tool === "grammar" ? "Corrected text" : tool === "summarize" ? "Summary" : "Improved text"}>
        <header><h3>{tool === "grammar" ? "Corrected text" : tool === "summarize" ? "Summary" : "Improved text"}</h3>
          {tool === "paraphrase" && result && outcome !== "refused" && resultCurrent && <span className="rf-badge">{modeLabel(result.mode)} · not saved</span>}
        </header>

        {tool !== "grammar" && running && <div role="status" className="rf-progress">
          {!progressLost && <span className="studio-spinner" aria-hidden="true" />}
          <span>{progressLost ? "Connection lost while checking progress. Your text is unchanged." : phase}
            {elapsed !== null && Number.isFinite(elapsed) ? ` (${elapsed}s)` : ""}</span>
          <button type="button" className="rf-link" onClick={() => void cancel()}>Cancel</button></div>}

        {tool !== "grammar" && runFailed && <div className="rf-failed" role="status">
          <strong>{run!.status === "cancelled" ? "Cancelled. Your text is unchanged."
            : UNAVAILABLE.includes(run!.reason ?? "") ? "The AI writing service is temporarily unavailable. Your manuscript is safe."
              : "The request could not be completed. Your text is unchanged."}</strong>
          {run!.status !== "cancelled" && UNAVAILABLE.includes(run!.reason ?? "") && <p className="rf-muted">You can still edit your text and use Quick Grammar Check.</p>}
          <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy}
            onClick={() => void act("retry", async () => { const resumed = await performRunAction(project.id, run!.id, "retry");
              setRuns(rows => ({ ...rows, [resumed.id]: resumed })); })}>Try Again</button></div>
        </div>}

        {tool === "paraphrase" && !request && <div className="rf-empty-pane">
          <p><strong>{scopeLabel("Ready to improve", section.title, scope)}</strong> in the {modeLabel(mode)} style.</p>
          <p className="rf-muted">{REFINE_MODES.find(row => row.id === mode)?.hint}. Select text on the left to work on part of the section.</p>
          {dirty && <p className="rf-muted">Save or discard your edits first, so the improvement is based on the saved text.</p>}
        </div>}
        {tool === "paraphrase" && result && !running && !resultCurrent && <div className="rf-empty-pane" role="status">
          <p>This suggestion was made for an earlier version of the text and can no longer be applied.</p>
          <button type="button" className="studio-button" disabled={!accountReady || !!busy || dirty} onClick={() => void improve(false)}>Improve again</button></div>}
        {tool === "paraphrase" && result && resultCurrent && outcome === "refused" && !editing && <div className="rf-failed" role="status">
          <strong>{OUTCOME_TEXT.refused}</strong>
          {firstFailure && <p>{plainReason(firstFailure.code)}</p>}
          {failedSegment && <dl>
            <div><dt>Your sentence</dt><dd>{failedSegment.before}</dd></div>
            <div className="rejected"><dt>Not offered</dt><dd>{failedSegment.after || "(sentence removed)"}</dd></div></dl>}
          <button type="button" className="rf-link" aria-expanded={details} onClick={() => setDetails(value => !value)}>{details ? "Hide details" : "Show details"}</button>
          {details && <ul className="rf-details">{(result.failures ?? []).map((failure, at) => <li key={at}><b>{failure.message}</b>
            {failure.detail && <> Affected: <code>{failure.detail}</code></>}<br /><small>{failureAdvice(failure.code)}</small>
            {failure.evidence?.quote && <blockquote>{failure.evidence.quote}</blockquote>}</li>)}</ul>}
          <div className="rf-actions">
            <button type="button" className="studio-button" disabled={!accountReady || !!busy || anyActive} onClick={() => void improve(true, result.mode)}>Try Again</button>
            <button type="button" className="studio-button secondary" onClick={() => setEditing({ key, text: result.original ?? "", original: result.original ?? "", start: result.start, end: result.end })}>Edit Myself</button>
            <button type="button" className="studio-button secondary" onClick={() => void reject()}>Keep Original</button></div>
        </div>}
        {tool === "paraphrase" && result && resultCurrent && outcome === "unchanged" && !editing && <div className="rf-empty-pane" role="status">
          <p><strong>{OUTCOME_TEXT.unchanged}</strong></p>
          <p className="rf-muted">The {modeLabel(result.mode)} style kept your text as it is. Well-written text may need no change; you can also try another version or style.</p>
          <div className="rf-actions">
            <button type="button" className="studio-button" disabled={!accountReady || !!busy || anyActive} onClick={() => void improve(true, result.mode)}>Try Another Version</button>
            <button type="button" className="studio-button secondary" onClick={() => void reject()}>Close</button></div>
        </div>}
        {tool === "paraphrase" && result && resultCurrent && outcome && ["rewrite", "minor", "partial"].includes(outcome) && !editing && <>
          {OUTCOME_TEXT[outcome] && <p className={`rf-outcome ${outcome}`} role="status">{OUTCOME_TEXT[outcome]}</p>}
          <label className="rf-toggle"><input type="checkbox" checked={showChanges} onChange={event => setShowChanges(event.target.checked)} /> Show changes</label>
          <div className="rf-text rf-proposal">
            {(result.original ?? "").slice(0, (result.segments![0]?.start ?? result.start) - result.start)}
            {result.segments!.map((segment, at) => {
              const gap = (result.original ?? "").slice(segment.end - result.start, (result.segments![at + 1]?.start ?? result.end) - result.start);
              if (!segment.changed) return <span key={segment.id}>{segment.before}{gap}</span>;
              const on = keep.has(segment.id);
              return <span key={segment.id}><span className={`rf-change${on ? "" : " off"}`}>
                {showChanges && on ? diffNodes(segment.before, segment.after) : on ? segment.after : segment.before}
                <span className="rf-decide">
                  <button type="button" aria-pressed={on} title="Use the improved sentence" aria-label="Use the improved sentence"
                    onClick={() => setAccepted(rows => ({ ...rows, [request!.runId]: new Set(keep).add(segment.id) }))}>✓</button>
                  <button type="button" aria-pressed={!on} title="Keep your sentence" aria-label="Keep your sentence"
                    onClick={() => setAccepted(rows => { const next = new Set(keep); next.delete(segment.id); return { ...rows, [request!.runId]: next }; })}>✕</button>
                </span></span>{gap}</span>;
            })}
          </div>
          {!!result.held_back?.length && <div className="rf-held">
            <strong>{plural(result.held_back.length, "sentence")} kept as you wrote {result.held_back.length === 1 ? "it" : "them"}</strong>
            <ul>{result.held_back.map(row => <li key={row.segment}><q>{row.before}</q> <small>{plainReason(row.codes[0] ?? "")}</small>
              <button type="button" className="rf-link" disabled={!accountReady || anyActive || dirty} onClick={() => {
                const segment = result.segments?.find(item => item.id === row.segment);
                if (segment) void improve(true, result.mode, { start: segment.start, end: segment.end, kind: "sentence",
                  words: (segment.before.match(/\S+/g) ?? []).length });
              }}>Try this sentence again</button></li>)}</ul></div>}
          <footer className="rf-sticky">
            <div className="rf-actions">
              <button type="button" className="studio-button" disabled={!accountReady || !!busy || !keep.size} onClick={() => void accept()}>{busy === "accept" ? "Saving…" : "Accept Changes"}</button>
              <button type="button" className="studio-button secondary" onClick={() => setEditing({ key, text: refinedText, original: result.original ?? "", start: result.start, end: result.end })}>Edit Myself</button>
              <button type="button" className="studio-button secondary" disabled={!!busy} onClick={() => void reject()}>Reject</button>
              <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy || anyActive} onClick={() => void improve(true, result.mode)}>Try Another Version</button>
              <button type="button" className="rf-link" onClick={() => void navigator.clipboard?.writeText(refinedText)}>Copy</button>
            </div>
            <span className="rf-muted rf-totals">{totals ? `${totals.modified} changed · ${totals.added} added · ${totals.removed} removed words` : ""}
              {callsOf(run) ? ` · ${plural(callsOf(run), "AI call")}` : " · reused, no new AI call"}{result.attempt ? ` · version ${result.attempt + 1}` : ""}</span>
            {["unavailable", "timeout"].includes(result.checks?.semantic?.status ?? "")
              ? <p className="rf-warning" role="status">The automatic meaning check could not run this time. Protected research information was kept,
                but read each changed sentence carefully before accepting it.</p>
              : <p className="rf-muted">Protected research information was kept. Read the result yourself: automatic checks cannot judge every word choice.</p>}
          </footer>
        </>}
        {editing && editing.key === key && <div className="rf-manual">
          <p className="rf-muted">Edit the text below. It is checked again before it is saved, and it is saved as your own edit.</p>
          <textarea aria-label="Edit the improved text" value={editing.text} rows={14} onChange={event => setEditing({ ...editing, text: event.target.value })} />
          {editCheck && (editCheck.missing_protected.length > 0 || editCheck.new_numbers.length > 0 || editCheck.writing.introduced.length > 0) &&
            <ul className="rf-details">{[...editCheck.missing_protected.map(text => `“${text}” is missing or changed`),
              ...editCheck.new_numbers.map(text => `New number: ${text}`),
              ...editCheck.writing.introduced.map(row => `${row.excerpt}: ${row.explanation}`)].map(text => <li key={text}>{text}</li>)}</ul>}
          <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy || editing.text === editing.original}
            onClick={() => void saveEdit()}>{busy === "edit" ? "Saving…" : "Save Changes"}</button>
            <button type="button" className="studio-button secondary" onClick={() => setEditing({ ...editing, text: editing.original })}>Restore original wording</button>
            <button type="button" className="studio-button secondary" onClick={() => setEditing(null)}>Cancel</button></div>
        </div>}

        {tool === "grammar" && <div className="rf-grammar">
          <div className="rf-actions">
            <button type="button" className="studio-button" disabled={grammar?.status === "checking"} onClick={() => checkGrammar()}>
              {grammar?.status === "checking" ? "Checking…" : grammar ? "Check Again" : "Check Grammar"}</button>
            <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy || running || dirty}
              title={dirty ? "Save your changes first" : "Optional AI proofreading of the same text"}
              onClick={() => void startOperation("proofread", "grammar")}>{running ? "Deep check running…" : "Deep Grammar Check (uses AI)"}</button>
          </div>
          {grammar?.status === "failed" && <p className="rf-alert" role="alert">Grammar check failed. Your text is unchanged. Try again.</p>}
          {grammarStale && <p className="rf-muted" role="status">The text changed since the last check. Press Check Again.</p>}
          {grammar?.status === "done" && !grammarStale && !correctionCount && <p className="rf-outcome rewrite" role="status">
            No grammar issues detected.{grammar.ms !== undefined ? ` Checked offline in ${grammar.ms} ms.` : ""}</p>}
          {running && <p role="status" className="rf-muted"><span className="studio-spinner" aria-hidden="true" /> {phase}{elapsed !== null ? ` (${elapsed}s)` : ""}
            {" "}<button type="button" className="rf-link" onClick={() => void cancel()}>Cancel</button></p>}
          {runFailed && <p className="rf-muted" role="status">{UNAVAILABLE.includes(run!.reason ?? "") ? "The AI service is unavailable, so the Deep Grammar Check did not run. Quick Grammar Check still works."
            : "The Deep Grammar Check could not be completed."}</p>}
          {grammar?.status === "done" && !grammarStale && correctionCount > 0 && <div className="rf-text rf-corrected" aria-label="Corrected text preview">{(() => {
            const out: ReactNode[] = []; let cursor = grammar.start;
            for (const row of allGrammar.filter(item => item.replacement !== null)) {
              if (row.start < cursor) continue;
              out.push(draft.slice(cursor, row.start), <del key={`d${row.start}`}>{row.original}</del>, <ins key={`i${row.start}`}>{row.replacement}</ins>);
              cursor = row.end;
            }
            out.push(draft.slice(cursor, grammar.start + grammar.text.length));
            return out;
          })()}</div>}
          {grammar?.status === "done" && !grammarStale && allGrammar.length > 0 && <>
            {correctionCount > 0 && <p className="rf-muted">{plural(correctionCount, "correction")}
              {grammar.ms !== undefined ? ` · found offline in ${grammar.ms} ms` : ""}{deepRows.length ? ` · ${deepRows.length} from the AI check` : ""}</p>}
            <ul className="rf-issues">{allGrammar.map(row => <li key={`${row.start}:${row.original}`} className={row.replacement === null ? "note" : "error"}>
              <div>{row.replacement !== null ? <><del>{row.original.trim() || "␣"}</del> → <ins>{row.replacement.trim() || "(remove)"}</ins></>
                : <span className="rf-note-label">Style note</span>}
                {row.origin === "model" && <span className="rf-pill">AI</span>}<small>{row.explanation}</small></div>
              <div className="rf-issue-actions">
                {row.replacement !== null && <button type="button" onClick={() => applyCorrections([row])}>Accept</button>}
                <button type="button" onClick={() => setIgnored(set => new Set(set).add(`${row.start}:${row.original}`))}>Ignore</button></div>
            </li>)}</ul>
          </>}
          <div className="rf-actions">
            {correctionCount > 0 && !grammarStale && <button type="button" className="studio-button" onClick={() => applyCorrections(allGrammar)}>Accept All Corrections</button>}
            {undoStack.length > 0 && <button type="button" className="studio-button secondary" onClick={undoCorrection}>Undo</button>}
          </div>
          {dirty && stored?.source === "suggestions" && <p className="rf-muted">Accepted corrections are in Your text. Press Save Changes to keep them.</p>}
          <p className="rf-muted rf-small">Quick Grammar Check runs offline and finds spelling, agreement, verb-form, repetition, spacing, punctuation and capitalisation errors. It cannot judge every word choice; the Deep Grammar Check is optional.</p>
        </div>}

        {tool === "summarize" && <div className="rf-grammar">
          <div className="rf-seg" role="radiogroup" aria-label="Summary style">
            {(["key_points", "key_findings", "paragraph"] as const).map(item => <button key={item} type="button" role="radio" aria-checked={summaryStyle === item}
              onClick={() => setSummaryStyle(item)}>{{ key_points: "Key points", key_findings: "Key findings", paragraph: "Paragraph" }[item]}</button>)}</div>
          {scope.words < 60 && <p className="rf-muted">This passage is short, so a summary may not be much shorter.</p>}
          <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy || running || dirty}
            onClick={() => void startOperation("summarize", "summarize")}>{running ? "Summarizing…" : "Summarize (uses AI)"}</button></div>
          {summary?.status === "proposed" && <div className="rf-summary">
            {summary.summary && <p>{summary.summary}</p>}
            {!!summary.points?.length && <ul>{summary.points.map(point => <li key={point}>{point}</li>)}</ul>}
            <p className="rf-muted">Shown separately; your text is not replaced.</p>
            <button type="button" className="rf-link" onClick={() => void navigator.clipboard?.writeText(
              [summary.summary, ...(summary.points ?? []).map(point => `• ${point}`)].filter(Boolean).join("\n"))}>Copy summary</button>
          </div>}
          {summary?.status === "failed" && <p className="rf-alert">{plainReason(summary.failures?.[0]?.code ?? "")} No summary is shown.</p>}
        </div>}

        {tool === "paraphrase" && !running && !editing && (!request || runFailed) && <div className="rf-primary-row">
          <button type="button" className="rf-primary" disabled={!accountReady || !!busy || anyActive || dirty || (mode === "custom" && !instructions.trim())}
            onClick={() => void improve(false)}>{busy === "improve" ? "Starting…" : "Improve Writing"}</button>
          <span className="rf-muted">{scopeLabel(verb, section.title, scope)} · {modeLabel(mode)}</span>
        </div>}
      </article>
    </div>

    <nav className="rf-nav" aria-label="Sections">
      <button type="button" className="studio-button secondary" disabled={index <= 0} onClick={() => changeSection(sections[index - 1].id)}>← Previous Section</button>
      <span className="rf-muted">{refinedSections.size} of {plural(sections.length, "section")} refined · {plural(appliedCount, "change")} saved
        {attention.size ? ` · ${attention.size} need${attention.size === 1 ? "s" : ""} attention` : ""} · refinement is optional</span>
      <button type="button" className="studio-button secondary" disabled={index >= sections.length - 1} onClick={() => changeSection(sections[index + 1].id)}>Next Section →</button>
      <button type="button" className="studio-button" onClick={() => {
        if (Object.keys(drafts).length && !window.confirm("Some sections have unsaved edits. They stay in this browser tab. Continue anyway?")) return;
        onOriginality(); }}>Continue to Originality Check</button>
    </nav>

    {panel && <aside className="rf-drawer" aria-label={TITLES[panel]}>
      <header><h3>{TITLES[panel]}</h3><button type="button" aria-label="Close panel" onClick={() => setPanel(null)}>×</button></header>

      {panel === "protected" && <>
        <p className="rf-muted">Found automatically and always kept exactly as written. Every suggestion is checked against them before it is offered.</p>
        {protectedByKind.filter(([kind]) => kind !== "frozen").map(([kind, items]) => <section key={kind} className="rf-group">
          <h4>{KIND_LABEL[kind] ?? kind} <span>{items.length}</span></h4><p className="rf-muted">{items[0].reason}</p>
          <div className="rf-chips">{items.slice(0, 40).map(item => <span key={item.text} className={`rf-term kind-${kind}`}>{item.text}</span>)}</div>
        </section>)}
        <section className="rf-group"><h4>Kept by you <span>{frozen.length}</span></h4>
          <p className="rf-muted">Terms you asked CiteWise to keep. Select words in your text and choose Keep This Term to add one.</p>
          <div className="rf-chips">{frozen.map(term => <span key={term} className="rf-term kind-frozen">{term}
            <button type="button" aria-label={`Stop keeping ${term}`} onClick={() => update({ refineFrozen: frozen.filter(item => item !== term) })}>×</button></span>)}</div></section>
      </>}

      {panel === "compare" && <>
        <p className="rf-muted">{scopeLabel("Compare styles for", section.title, scope)}. Each style is one AI request on the same text.</p>
        <div className="rf-chips">{PRIMARY_MODES.map(id => <button key={id} type="button" className="rf-term-btn" aria-pressed={compareModes.has(id)}
          onClick={() => setCompareModes(rows => { const next = new Set(rows); if (next.has(id)) next.delete(id); else if (next.size < 3) next.add(id); return next; })}>
          {modeLabel(id)}</button>)}</div>
        <div className="rf-actions"><button type="button" className="studio-button" disabled={!accountReady || !!busy || anyActive || dirty || compareModes.size < 2}
          onClick={() => void act("compare", async () => { for (const each of compareModes) {
            const id = requestKey(section.id, draft, scope, "paraphrase", each);
            if (!requests[id]) await startRewrite(section.id, draft, scope, each, attempts.current[id] ?? 0); } setTool("paraphrase"); })}>
          {`Compare ${compareModes.size} styles`}</button></div>
        <ul className="rf-usage">{[...compareModes].map(id => { const each = requests[requestKey(section.id, draft, scope, "paraphrase", id)];
          const data = each && resultOf(runs[each.runId])[0];
          return <li key={id}><button type="button" className="rf-link" aria-pressed={tool === "paraphrase" && mode === id} onClick={() => { setTool("paraphrase"); setMode(id); }}>{modeLabel(id)}</button>
            <span>{!each ? "not requested" : isActive(runs[each.runId]) ? "running" : data ? { rewrite: "ready", minor: "minor corrections", partial: "partly ready",
              unchanged: "no change", refused: "not offered" }[outcomeOf(data)] : runs[each.runId]?.status}</span></li>; })}</ul>
        <p className="rf-muted">Select a style to see its result in the Improved text panel.</p>
      </>}

      {panel === "history" && <>
        <p className="rf-muted">{section.title}. Each saved change keeps the previous version; Undo restores it.</p>
        {!historyRows.length && <p className="rf-muted">No saved changes to this section yet.</p>}
        <ol className="rf-history">{historyRows.map(({ row, pair }, at) => <li key={row.id} className={row.status}>
          <div><strong>{OPERATION_LABEL[row.source] ?? row.source}{row.mode ? ` · ${modeLabel(row.mode)}` : ""}</strong>
            <small>{new Date(serverTime(row.created)).toLocaleString()} · {row.wordsBefore} → {row.wordsAfter} words{row.status === "restored" ? " · restored" : ""}
              {["unavailable", "timeout"].includes((row.checks as { semantic?: { status?: string } } | undefined)?.semantic?.status ?? "")
                ? " · meaning check did not run" : ""}</small></div>
          <div className="rf-actions">
            {pair.before !== null && pair.after !== null && <button type="button" className="rf-link" onClick={() => setHistoryOpen(historyOpen === row.id ? "" : row.id)}>
              {historyOpen === row.id ? "Hide comparison" : "Compare before and after"}</button>}
            {at === 0 && row.status === "applied" && canUndo && <button type="button" className="studio-button secondary" disabled={!accountReady || !!busy}
              onClick={() => void undo(section.id)}>Undo</button>}
          </div>
          {historyOpen === row.id && pair.before !== null && pair.after !== null && <p className="rf-history-diff">{diffNodes(pair.before, pair.after)}</p>}
        </li>)}</ol>
      </>}

      {panel === "stats" && <>
        <dl className="rf-stats">
          <div><dt>Words</dt><dd>{statsBefore.words}{statsAfter && <> → {statsAfter.words}</>}</dd></div>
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
        <p className="rf-muted">Writing statistics describe style only. They say nothing about correctness, originality or who wrote the text.</p>
      </>}
    </aside>}
  </section>;
}
