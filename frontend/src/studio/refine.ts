// Pure helpers for Refine & Polish: options, text statistics, selection scopes, change composition and a small
// academic thesaurus. No network and no model.
import type { DiffPart } from "./sectionEditing";

export const REFINE_MODES = [
  { id: "standard", label: "Standard", hint: "Clearer wording, same meaning" },
  { id: "academic", label: "Academic", hint: "Formal scholarly register" },
  { id: "fluency", label: "Fluency", hint: "Fix awkward phrasing" },
  { id: "formal", label: "Formal", hint: "No contractions or colloquialisms" },
  { id: "simplify", label: "Simplify", hint: "Plainer words, shorter sentences" },
  { id: "shorten", label: "Shorten", hint: "Remove redundancy" },
  { id: "expand", label: "Expand", hint: "Explain what is already said" },
  { id: "grammar", label: "Grammar only", hint: "Correct errors, nothing else" },
  { id: "natural", label: "Natural writing", hint: "Varied, readable rhythm" },
  { id: "custom", label: "Custom", hint: "Your own instruction" },
] as const;
export type RefineMode = typeof REFINE_MODES[number]["id"];

export const STRENGTHS = [
  { id: "minimal", label: "Minimal", hint: "Change as few words as possible" },
  { id: "light", label: "Light", hint: "Small wording changes" },
  { id: "balanced", label: "Balanced", hint: "Rephrase where it helps" },
  { id: "substantial", label: "Substantial", hint: "Restructure sentences" },
  { id: "extensive", label: "Extensive", hint: "Rewrite freely, same facts" },
] as const;
export type Strength = typeof STRENGTHS[number]["id"];
export type Scope = "manuscript" | "section" | "paragraph" | "sentence";
export type Operation = "rewrite" | "proofread" | "synonyms" | "summarize";

export type ProtectedItem = { text: string; kind: string; reason: string };
export type Suggestion = { id?: string; start: number; end: number; original: string; replacement: string | null; category: string;
  severity: "error" | "suggestion"; explanation: string; origin: "rule" | "model"; sentence?: string };
export type RefineSegment = { id: string; start: number; end: number; before: string; after: string; changed: boolean; claim_ids: string[] };
export type RefineFailure = { code: string; message: string; segment?: string | null; detail?: string };
export type RefineResult = {
  kind: "refinement"; operation: Operation; mode: RefineMode; strength: Strength; scope: Scope; section_id: string;
  start: number; end: number; section_title?: string; base_hash?: string; original?: string; protected?: ProtectedItem[];
  status: "proposed" | "failed"; refined?: string; words_before?: number; words_after?: number; segments?: RefineSegment[];
  claims?: { id: string; before: string; after: string; status: string; previous_status?: string }[];
  failures?: RefineFailure[]; checks?: { protected?: string; semantic?: { status: string }; verification?: { status: string; claims?: number; supported?: number } };
  suggestions?: Suggestion[]; dropped_suggestions?: number;
  target?: string; target_start?: number; target_end?: number; alternatives?: { text: string; note: string }[];
  summary?: string; points?: string[]; summary_style?: "paragraph" | "key_points";
};
export type RefinementEntry = { id: string; runId: string; sectionId: string; scope: string; operation: string; mode?: string | null;
  strength?: string | null; source: string; wordsBefore: number; wordsAfter: number; claimsRechecked: number; created: string;
  status: "applied" | "restored"; checks?: Record<string, unknown> };

const SENTENCE_END = /(?<![A-Z]\.[A-Z]|\b(?:et al|e\.g|i\.e|Fig|Figs|Eq|Eqs|No|vs|cf|approx|Dr|Prof))[.!?]["”’)\]]*(?=\s+|$)/gu;

/** Sentence boundaries [start, end) in text, ignoring common abbreviations. */
export function sentences(text: string): [number, number][] {
  const rows: [number, number][] = [];
  let start = text.search(/\S/u);
  if (start < 0) return rows;
  for (const match of text.matchAll(SENTENCE_END)) {
    const end = (match.index ?? 0) + match[0].length;
    if (end > start && text.slice(start, end).trim()) rows.push([start, end]);
    const next = text.slice(end).search(/\S/u);
    if (next < 0) return rows;
    start = end + next;
  }
  if (text.slice(start).trim()) rows.push([start, text.trimEnd().length]);
  return rows;
}

export function paragraphs(text: string): [number, number][] {
  const rows: [number, number][] = [];
  const pattern = /[^\n]+(?:\n(?!\s*\n)[^\n]*)*/gu;
  for (const match of text.matchAll(pattern)) {
    const value = match[0];
    const lead = value.length - value.trimStart().length;
    if (value.trim()) rows.push([(match.index ?? 0) + lead, (match.index ?? 0) + value.trimEnd().length]);
  }
  return rows;
}

/** The sentence or paragraph range containing [start, end), widened to whole units. */
export function scopeRange(text: string, scope: "sentence" | "paragraph", start: number, end = start): [number, number] {
  const rows = scope === "sentence" ? sentences(text) : paragraphs(text);
  const touched = rows.filter(([from, to]) => from < Math.max(end, start + 1) && to > start);
  if (!touched.length) {
    const next = rows.find(([from]) => from >= start) ?? rows.at(-1);
    return next ?? [0, text.length];
  }
  return [touched[0][0], touched.at(-1)![1]];
}

const words = (text: string) => text.match(/[\p{L}\p{N}][\p{L}\p{N}'’-]*/gu) ?? [];

export function syllables(word: string) {
  const clean = word.toLowerCase().replace(/[^a-z]/g, "");
  if (!clean) return 0;
  if (clean.length <= 3) return 1;
  const trimmed = clean.replace(/(?:[^laeiouy]es|ed|[^laeiouy]e)$/u, "").replace(/^y/u, "");
  return Math.max(1, (trimmed.match(/[aeiouy]{1,2}/gu) ?? []).length);
}

const STOP = new Set(("the a an and or of to in on for with by as at from that this these those is are was were be been being it its " +
  "their there which who whom whose than then into over under also not no but if so such can may might will would should could has have had " +
  "we our they them he she his her you your i").split(" "));

export type TextStats = { words: number; characters: number; charactersNoSpaces: number; sentences: number; paragraphs: number;
  averageSentence: number; readingEase: number | null; gradeLevel: number | null; longSentences: number; repeated: { word: string; count: number }[] };

/** Plain counts and the Flesch formulas. These describe the text; they are not a quality, originality or authorship score. */
export function textStats(text: string): TextStats {
  const list = words(text);
  const sentenceCount = sentences(text).length;
  const syllableCount = list.reduce((sum, word) => sum + syllables(word), 0);
  const counts = new Map<string, number>();
  for (const word of list) {
    const key = word.toLowerCase();
    if (key.length > 3 && !STOP.has(key) && !/\d/u.test(key)) counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  const perSentence = sentenceCount ? list.length / sentenceCount : 0;
  const perWord = list.length ? syllableCount / list.length : 0;
  return {
    words: list.length, characters: text.length, charactersNoSpaces: text.replace(/\s/gu, "").length,
    sentences: sentenceCount, paragraphs: paragraphs(text).length, averageSentence: Math.round(perSentence * 10) / 10,
    readingEase: list.length >= 10 && sentenceCount ? Math.round((206.835 - 1.015 * perSentence - 84.6 * perWord) * 10) / 10 : null,
    gradeLevel: list.length >= 10 && sentenceCount ? Math.round((0.39 * perSentence + 11.8 * perWord - 15.59) * 10) / 10 : null,
    longSentences: sentences(text).filter(([from, to]) => words(text.slice(from, to)).length > 35).length,
    repeated: [...counts].filter(([, count]) => count >= 3).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .slice(0, 6).map(([word, count]) => ({ word, count })),
  };
}

export function readingLabel(score: number | null) {
  if (score === null) return "Too short to estimate";
  if (score >= 60) return "Plain";
  if (score >= 30) return "Fairly difficult (typical of research writing)";
  return "Very difficult";
}

/** Word-level change counts for a diff: added, removed, modified (a removal next to an addition) and kept words. */
export function diffSummary(parts: DiffPart[]) {
  const count = (text: string) => words(text).length;
  let added = 0, removed = 0, modified = 0, kept = 0;
  for (let index = 0; index < parts.length; index++) {
    const part = parts[index];
    const next = parts[index + 1];
    if (part.kind === "same") kept += count(part.text);
    else if (part.kind === "removed" && next?.kind === "added") {
      const before = count(part.text), after = count(next.text);
      modified += Math.min(before, after);
      removed += Math.max(0, before - after);
      added += Math.max(0, after - before);
      index++;
    } else if (part.kind === "removed") removed += count(part.text);
    else added += count(part.text);
  }
  return { added, removed, modified, kept };
}

/** Text of [start, end) with each segment taken from `after` when accepted, otherwise from `before`. */
export function composeSegments(body: string, start: number, end: number, segments: RefineSegment[], accepted: Set<string>) {
  let text = "";
  let cursor = start;
  for (const segment of [...segments].sort((a, b) => a.start - b.start)) {
    text += body.slice(cursor, segment.start) + (accepted.has(segment.id) ? segment.after : segment.before);
    cursor = segment.end;
  }
  return text + body.slice(cursor, end);
}

export /** The proposal's range with accepted changes, built from the text the proposal was made for (never the current text). */
function proposalText(result: RefineResult, keep: Set<string>) {
  const original = result.original ?? "";
  return composeSegments(original, 0, original.length, (result.segments ?? []).map(row => ({ ...row, start: row.start - result.start,
    end: row.end - result.start })), keep);
}

/** Apply accepted proofreading suggestions inside [start, end) of body. Overlapping suggestions keep the first one. */
export function applySuggestions(body: string, start: number, end: number, suggestions: Suggestion[]) {
  let text = "";
  let cursor = start;
  for (const row of [...suggestions].sort((a, b) => a.start - b.start)) {
    if (row.replacement === null || row.start < cursor || row.end > end) continue;
    text += body.slice(cursor, row.start) + row.replacement;
    cursor = row.end;
  }
  return text + body.slice(cursor, end);
}

/** Positions of protected items in text (exact matches, every occurrence, longest first, no overlaps). */
export function protectedRanges(text: string, items: ProtectedItem[]) {
  const ranges: { start: number; end: number; item: ProtectedItem }[] = [];
  for (const item of [...items].sort((a, b) => b.text.length - a.text.length)) {
    if (!item.text) continue;
    let from = 0;
    for (;;) {
      const index = text.indexOf(item.text, from);
      if (index < 0) break;
      const end = index + item.text.length;
      if (!ranges.some(row => index < row.end && end > row.start)) ranges.push({ start: index, end, item });
      from = end;
    }
  }
  return ranges.sort((a, b) => a.start - b.start);
}

const THESAURUS: Record<string, string[]> = {
  show: ["demonstrate", "indicate", "reveal", "suggest"], shows: ["demonstrates", "indicates", "reveals", "suggests"],
  showed: ["demonstrated", "indicated", "revealed", "found"], use: ["employ", "apply", "adopt"], used: ["employed", "applied", "adopted"],
  uses: ["employs", "applies", "adopts"], important: ["significant", "central", "notable", "essential"], big: ["large", "substantial", "considerable"],
  many: ["numerous", "several", "a range of"], increase: ["rise", "growth", "gain"], increased: ["rose", "grew", "was higher"],
  decrease: ["decline", "reduction", "fall"], decreased: ["declined", "fell", "was lower"], help: ["support", "assist", "enable"],
  helps: ["supports", "assists", "enables"], get: ["obtain", "acquire", "receive"], got: ["obtained", "acquired", "received"],
  find: ["identify", "observe", "detect"], found: ["identified", "observed", "reported"], look: ["examine", "investigate", "inspect"],
  looked: ["examined", "investigated", "assessed"], method: ["approach", "procedure", "technique"], methods: ["approaches", "procedures", "techniques"],
  result: ["outcome", "finding"], results: ["outcomes", "findings"], problem: ["issue", "challenge", "difficulty"],
  problems: ["issues", "challenges", "difficulties"], good: ["effective", "favourable", "strong"], bad: ["poor", "adverse", "weak"],
  clear: ["evident", "apparent", "distinct"], main: ["principal", "primary", "central"], about: ["approximately", "regarding", "concerning"],
  because: ["since", "as", "given that"], also: ["additionally", "further", "likewise"], but: ["however", "yet", "although"],
  however: ["nevertheless", "nonetheless", "yet"], so: ["therefore", "thus", "consequently"], thus: ["therefore", "hence", "consequently"],
  explain: ["account for", "clarify", "describe"], study: ["investigation", "analysis", "research"], studies: ["investigations", "analyses", "reports"],
  examine: ["investigate", "assess", "analyse"], suggest: ["indicate", "imply", "point to"], suggests: ["indicates", "implies", "points to"],
  affect: ["influence", "shape", "alter"], affects: ["influences", "shapes", "alters"], effect: ["impact", "influence", "consequence"],
  effects: ["impacts", "influences", "consequences"], need: ["require", "call for"], needs: ["requires", "calls for"],
  often: ["frequently", "commonly", "regularly"], very: ["highly", "particularly", "considerably"], enough: ["sufficient", "adequate"],
  start: ["begin", "initiate", "commence"], end: ["conclude", "finish", "complete"], try: ["attempt", "seek", "aim"],
  way: ["manner", "approach", "means"], ways: ["approaches", "means", "methods"], part: ["component", "element", "portion"],
  key: ["central", "principal", "crucial"], new: ["novel", "recent", "emerging"], aim: ["objective", "goal", "purpose"],
  improve: ["enhance", "strengthen", "refine"], improved: ["enhanced", "strengthened", "refined"], change: ["alteration", "shift", "modification"],
  changes: ["alterations", "shifts", "modifications"], compare: ["contrast", "evaluate against", "set against"],
  data: ["evidence", "observations", "measurements"], focus: ["concentrate", "centre", "emphasise"], provide: ["offer", "supply", "deliver"],
  provides: ["offers", "supplies", "delivers"], several: ["multiple", "various", "a number of"], common: ["frequent", "widespread", "prevalent"],
  limited: ["restricted", "constrained", "narrow"], approach: ["method", "strategy", "framework"], role: ["function", "part", "contribution"],
};

/** Common academic alternatives for one word, matching its capitalisation. Empty when the word is not listed. */
export function localSynonyms(word: string): string[] {
  const key = word.toLowerCase();
  const options = THESAURUS[key] ?? [];
  const capital = word[0] && word[0] === word[0].toUpperCase() && word[0] !== word[0].toLowerCase();
  return options.map(option => capital ? option[0].toUpperCase() + option.slice(1) : option);
}

/** The whole word at [start, end) of text, or null when the range is not a single word. */
export function wordAt(text: string, start: number, end: number): { start: number; end: number; word: string } | null {
  let from = start, to = Math.max(end, start);
  while (from > 0 && /[\p{L}'’-]/u.test(text[from - 1])) from--;
  while (to < text.length && /[\p{L}'’-]/u.test(text[to])) to++;
  const word = text.slice(from, to);
  if (!word || to - from > 40 || !/^[\p{L}][\p{L}'’-]*$/u.test(word)) return null;
  return { start: from, end: to, word };
}

export const OPERATION_LABEL: Record<string, string> = { rewrite: "Rewrite", proofread: "Grammar", synonyms: "Synonym",
  summarize: "Summary", proposal: "Suggestion", partial: "Part of a suggestion", manual: "Manual edit", suggestions: "Grammar fixes",
  synonym: "Synonym", restore: "Restore" };

export function modeLabel(mode?: string | null) {
  return REFINE_MODES.find(row => row.id === mode)?.label ?? "";
}
