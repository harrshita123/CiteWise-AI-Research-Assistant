import type { RefinementEntry } from "./refine";
import type { CorrectionAudit, ScientificIssue } from "./scientificIssues";
import type { LiteratureReview } from "./reviewMatrix";
import type { OrchestraMaterials } from "./orchestraApi";

export type Mode = "new" | "similar";
export const studioStages = ["Understand", "Research", "Write", "Refine & Polish", "Originality Check", "Review & Export"] as const;
export type StudioStage = typeof studioStages[number];
/** Displayed stage names. The stored values stay unchanged so saved projects reopen at the same stage. */
export const stageLabel = (stage: StudioStage) => stage === "Originality Check" ? "Plagiarism & Originality" : stage;
export type Source = {
  id: string; title: string; authors: string; date: string; url: string;
  identity: string; provenance: "Library" | "Manually added" | "Academic discovery"; paperId?: string;
  doi?: string | null; venue?: string | null; abstract?: string | null; pdfUrl?: string | null;
  providers?: string[]; methods?: string[]; matches?: string[]; categories?: string[];
  registryId?: string; fullTextGrant?: string; publicationType?: string | null;
  fullTextStatus?: "evidence_indexed" | "full_text_retrieved" | "full_text_unavailable" | "processing_failed";
  fullTextReason?: string | null; recovered?: boolean;
  access?: "library" | "open_pdf" | "arxiv" | "open_access" | "metadata_only";
};
/** Plain-language reasons a source's full text could not be used (server acquisition failure codes). */
export const fullTextReasons: Record<string, string> = {
  access_refused: "the publisher refused automated access", not_found: "the open-access link no longer exists",
  connection_failed: "the host could not be reached", timeout: "the host did not respond in time",
  http_only_host: "the host offers no secure (HTTPS) download", not_pdf: "the link leads to a web page, not the paper",
  publication_identity_mismatch: "the downloaded file is a different publication or its DOI conflicts",
  no_candidate: "no open-access copy was found", rate_limited: "the host is limiting requests; try again later",
  server_error: "the host returned an error; try again later", too_large: "the file is larger than the upload limit",
  unavailable: "the copy could not be downloaded", unsafe_url: "the link is not a safe public address",
  unsafe_address: "the link is not a safe public address",
};

export function fullTextNote(source: Source) {
  if (source.fullTextStatus !== "full_text_unavailable" && source.fullTextStatus !== "processing_failed") return "";
  return source.fullTextReason ? `Not used as evidence: ${fullTextReasons[source.fullTextReason] ?? source.fullTextReason.replaceAll("_", " ")}.` : "";
}

export type Passage = { chunk_index: number; page_number: number; text: string; section?: string | null };
export type Trace = {
  id: string; name: string; page: number; passage: string; words: number; detected: boolean;
  purpose: string; pattern: string; evidence: string; adaptation: string;
  kind?: "heading" | "subheading" | "references"; confidence?: "clear" | "likely";
};
export type SectionState = "pending_verification" | "verified" | "needs_review" | "insufficient_evidence" | "draft" |
  "deterministic" | "author_supplied" | "references";
/** tally: cumulative counts of statements the writer drafted, dropped before verification (rejected), removed by
 *  final verification and rewritten from their source (revised). role: the section's semantic purpose. */
export type SectionTally = { drafted: number; rejected: number; removed: number; revised: number };
export type Section = { id: string; title: string; body: string; generated?: { runId: string; state: SectionState; missing?: string[];
  tally?: SectionTally; role?: string;
  /** Outcome of an evidence-preserving Improve Writing run. */
  revision?: { runId: string; status: string; verified_before: number; carried: number; restored: number; reverted: boolean;
    /** Fingerprint of the kept text after a reverted Improve; the server refuses another Improve on it. */
    bodyHash?: string;
    /** The author's decision on an applied Improve: kept or discarded. Undecided revisions show a review panel. */
    decided?: "kept" | "discarded" } } };
export type SectionSnapshot = { runId: string; body: string; generated?: Section["generated"] | null; claims: Claim[] };
export type Gap = { id: string; description: string; sourceId: string;
  kind: "Observation" | "Mock AI suggestion" | "Local suggestion" | "Potential gap" | "Documented limitation";
  page?: number | null; section?: string; evidenceIds?: string[] };
export const claimStatuses = ["Not checked", "Supported", "Partially supported", "Conflicting", "Unsupported"] as const;
export type ClaimStatus = typeof claimStatuses[number] | "Insufficient evidence" | "Framing";
export type Claim = { passageId?: string | null; identity?: string | null; sectionId?: string; contextVersion?: number;
  origin?: "generated"; runId?: string; supportingQuote?: string | null; reason?: string | null; hash?: string;
  sourceFormat?: "pdf" | "xml"; evidenceVersion?: string[]; id: string; text: string;
  sourceId: string; locator: string; passage: string; status: ClaimStatus; revisedFrom?: string };
export type Verification = { status: "complete" | "incomplete"; runId: string; counts: Record<string, number>;
  removed: { sectionId: string; text: string; status: string; reason?: string | null }[]; emptySections: string[]; failedBatches: number;
  revised?: { claimId: string; text: string }[] };
export type WritingEvidence = { id: string; source_id: string; paper_id: string; title: string; identity: string;
  page: number | null; section?: string | null; text: string; source_format?: "pdf" | "xml"; version?: string[] };
export type WritingPreview = {
  text: string; missing: string[]; claims: { text: string; passage_id?: string; source_id?: string;
    page?: number; supporting_quote?: string; status: Claim["status"] }[];
  evidence: WritingEvidence[]; section_kind: string; metadata_only_or_unavailable: number; failed_source_count: number;
  possible_conflict: boolean; project_version?: number; provider: string; dispatch_count: number; semantic_verification: string;
  usage?: { model?: string | null; role?: string | null; simulated_calls: number; input_tokens?: number | null; output_tokens?: number | null };
};
export type Suggestion = { preview?: WritingPreview; selection?: { start: number; end: number; text: string };  id: string; task: string; text: string; sectionId: string; state: "pending" | "inserted" | "dismissed"; question?: string };
export type Version = { id: string; date: string; title: string; sections: Section[]; claims?: Claim[] };
/** A table built from project records (never invented values); exported only once the author accepts it. */
export type ManuscriptTable = { id: string; kind: string; title: string; caption: string; columns: string[]; rows: string[][];
  sourceIds?: string[]; accepted?: boolean; dismissed?: boolean };
export type Project = {
  autoRecoverEvidence?: boolean;
  /** What the last completed evidence search was run for (topic, approved sources, target). Automatic searches
   * run again only when this changes; "Find more accessible sources" always runs. */
  evidenceRecoveredFor?: string;
  /** Set only when the author explicitly confirms they reviewed the manuscript. */
  authorReviewed?: boolean;
  /** The topic text the current research brief was prepared for. */
  briefTopic?: string;
  /** Suggested figures the author dismissed. */
  dismissedVisuals?: string[];
  /** Previous versions of sections changed by section actions (most recent last). */
  sectionHistory?: Record<string, SectionSnapshot[]>;
  /** Advisory whole-manuscript purpose review: problems quoted from each section, never rewritten automatically. */
  review?: { runId: string; sections: string[]; issues: { sectionId: string; kind: string; excerpt: string; suggestion: string }[];
    /** complete | partial | failed. Older saved reviews have no status. Sections in failedSections were not reviewed. */
    status?: "complete" | "partial" | "failed"; failedSections?: string[] };
  tables?: ManuscriptTable[];
  id: string; mode: Mode; step: number; stage?: StudioStage | "Format"; planningTopic?: string;
  localReferencePlan?: { sourceId: string; topic: string; direction: string; contribution: string; gap: string; paperType?: string }; updated: string; editor: boolean; title: string; topic: string;
  problem: string; objectives: string; assumptions: string; unknowns: string; contribution: string; researchQuestions?: string; direction?: string; domain?: string; rejectedSources?: string[]; replacedSources?: string[];
  decisions: string; comparison: string; findings: string; paperType: string; reference: Source | null; trace: Trace[];
  tracePartial: boolean; referenceDiagnostics?: { pageCount: number; readable: number; unreadable: number[];
    columns: number; truncated: boolean; classifications: Record<string, number> };
  pendingReferenceSources?: string[];
  preparedOutline?: string[];
  orchestraMaterials?: OrchestraMaterials;
  keywords?: string[]; scope?: string;
  verification?: Verification;
  references?: { sourceId: string; text: string; verified: boolean }[];
  followed: string[]; candidates: Source[]; approved: string[]; gaps: Gap[]; sections: Section[];
  current: string; claims: Claim[]; suggestions: Suggestion[]; versions: Version[]; feedback: string;
  ratings: Record<string, string>;
  literatureReview?: LiteratureReview;
  /** Latest originality state written by the orchestrator (the report itself is stored server-side). */
  originality?: { status: string; reportId?: string; attempt?: number; runId?: string; updated?: string;
    adjustedSimilarity?: number | null; rawSimilarity?: number | null; needsAuthor?: string[]; stopped?: string | null; restored?: string[];
    literature?: Record<string, { matches: number; matched_sources: string[]; pages: number[]; missing_attribution: number;
      alternative_passages: number; distinct_sources: number; needs_more_sources: boolean }> };
  /** Server-owned: claims the evidence check flagged for author review, kept apart from similarity matches. */
  scientificReview?: { issues: ScientificIssue[] };
  /** Server-owned audit of proposed, applied, rejected and author-confirmed claim corrections. */
  corrections?: CorrectionAudit[];
  /** Server-owned history of applied refinements (hashes and counts only). */
  refinements?: RefinementEntry[];
  /** Terms the author froze in Refine & Polish; never rewritten or offered synonyms. */
  refineFrozen?: string[];
  /** Author choices for the originality review; external_discovery is an explicit opt-in. */
  originalityPolicy?: { external_discovery?: boolean; external_limit?: number; max_revision_attempts?: number } | null;
  /** Publication metadata entered by the author for formatted output; nothing here is generated. */
  publication?: { template?: string; citation_style?: "numeric" | "none"; include_figures?: boolean; ai_disclosure?: string; full_width_figures?: string[]; authors?: { name: string; department: string; organization: string; city: string;
    country: string; email: string; orcid: string; corresponding: boolean }[]; running_title?: string;
    disclosure_of_interests?: string; acknowledgements?: string; page_limit?: number };
};

export const steps: Record<Mode, string[]> = {
  new: ["Topic", "First-principles planner", "Find related papers", "Approve sources", "Research gaps", "Paper type", "Outline"],
  similar: ["Reference PDF", "Review extracted structure", "Template Trace", "Original contribution", "Related papers", "Original outline"],
};
export function stageOf(project: Project): StudioStage {
  if (project.stage === "Format") return "Review & Export";
  if (project.stage && studioStages.includes(project.stage)) return project.stage;
  if (project.editor) return "Write";
  return project.step >= (project.mode === "new" ? 2 : 4) ? "Research" : "Understand";
}

export function suggestedType(topic: string) {
  if (/systematic review|literature review|meta.analysis|scoping review/i.test(topic)) return "Review";
  if (/theor(?:y|etical)|conceptual framework/i.test(topic)) return "Theoretical";
  if (/methodology|develop a method|validation protocol/i.test(topic)) return "Methodology";
  if (/compar|versus|vs/.test(topic.toLowerCase())) return "Comparative";
  if (/experiment|randomiz|randomis|controlled trial/i.test(topic)) return "Experimental";
  if (/case study/i.test(topic)) return "Case study";
  if (/observational|cohort/i.test(topic)) return "Observational";
  return "Review";
}

export const paperTypes = ["Review", "Narrative review", "Systematic review", "Comparative", "Experimental", "Methodology",
  "Theoretical", "Observational", "Case study", "Research proposal", "Other"];
export function createProject(mode: Mode): Project {
  return {
    id: crypto.randomUUID(), mode, step: 0, stage: "Understand", updated: new Date().toISOString(), editor: false, title: "", topic: "",
    problem: "", objectives: "", assumptions: "", unknowns: "", contribution: "", domain: "", decisions: "", comparison: "", findings: "",
    paperType: "Review", reference: null, trace: [], tracePartial: false, followed: [], candidates: [], approved: [], gaps: [],
    sections: [], current: "", claims: [], suggestions: [], versions: [], feedback: "", ratings: {},
  };
}
const outlines: Record<string, string[]> = {
  Experimental: ["Introduction", "Literature review", "Methodology", "Results", "Discussion", "Conclusion", "References"],
  Comparative: ["Introduction", "Comparison criteria", "Methodology", "Comparative results", "Discussion", "Conclusion", "References"],
  Review: ["Abstract", "Keywords", "Introduction", "Literature Search and Selection", "Background", "Comparative Analysis",
    "Discussion", "Limitations", "Research Gaps and Future Directions", "Conclusion", "References"],
  Methodology: ["Problem and objectives", "Existing methods", "Proposed method", "Evaluation design", "Limitations", "References"],
  Theoretical: ["Introduction", "Assumptions and definitions", "Theoretical framework", "Argument and implications", "Limitations", "References"],
  Observational: ["Introduction", "Study population and design", "Analysis", "Results", "Limitations", "References"],
  "Case study": ["Context", "Case selection and methods", "Observations", "Interpretation", "Limitations", "References"],
  Other: ["Introduction", "Background", "Main analysis", "Conclusion", "References"],
};
export function suggestedOutline(project: Project): string[] {
  if (project.preparedOutline?.length) {
    return [...new Map(project.preparedOutline.map(title => title.trim()).filter(Boolean)
      .map(title => [title.toLocaleLowerCase(), title])).values()];
  }
  const headings = project.mode === "similar" ? project.trace.filter(item => project.followed.includes(item.id))
    .map(item => item.name).filter(name => name !== "Unlabeled text") : [];
  const titles = headings.length ? [...headings, "Original contribution", "Limitations", "References"] : [...(outlines[project.paperType] ?? outlines.Other)];
  if (project.mode === "new" && project.approved.length && project.gaps.some(gap => gap.kind === "Observation")) {
    const references = titles.indexOf("References");
    titles.splice(references, 0, "Evidence gaps and research questions");
  }
  return [...new Set(titles)];
}

export function createOutline(project: Project): Section[] {
  return suggestedOutline(project).map(title => project.sections.find(section =>
    section.title.trim().toLocaleLowerCase() === title.trim().toLocaleLowerCase()) ?? {
    id: crypto.randomUUID(), title, body: "",
  });
}

const patterns: [RegExp, string, string, string][] = [
  [/abstract|summary|résumé|resumen/i, "Summarize the research", "Problem, approach, findings, implications", "Evidence for every stated result"],
  [/introduc|background|objective|aims|motivatio/i, "Establish the problem and objective", "Context, unresolved issue, research objective", "Prior studies and an explicit question"],
  [/method|material|design|protocol|procedure/i, "Explain how evidence was obtained", "Design, data, procedure, analysis", "Reproducible procedures and appropriate data"],
  [/result|finding|observation|evaluation/i, "Report observations", "Outcome grouped by question or measure", "Actual observations, measurements, or analyses"],
  [/limit|threat|constraint/i, "Describe limits on interpretation", "Constraint, impact, mitigation", "Concrete constraints and their consequences"],
  [/discus|interpret|implication|conclu/i, "Interpret evidence and its implications", "Key result, interpretation, scope", "Results and comparisons that support the interpretation"],
  [/literature|related work|review|prior work/i, "Position the research in existing work", "Themes, differences, unresolved questions", "Citations for each comparison"],
  [/reference|bibliogra/i, "Document the sources", "Consistent citation metadata", "Checked bibliographic details"],
];
export function traceDescription(name: string) {
  const match = patterns.find(([pattern]) => pattern.test(name));
  return {
    purpose: match?.[1] ?? "Show how this part of the paper is organized",
    pattern: match?.[2] ?? "Identify the role of this section from its context",
    evidence: match?.[3] ?? "Collect evidence appropriate to your own question",
    adaptation: "Use the structure where it fits your own research.",
  };
}

const knownHeading = /^(abstract|introduction|background|objective[s]?|methods?|materials and methods|methodology|experimental design|study design|results?|findings|discussion|limitations|conclusions?|related work|references|bibliography|résumé|resumen)\s*[:.]?$/i;
export function extractTrace(chunks: Passage[]): Trace[] {
  const groups: { name: string; chunks: Passage[] }[] = [];
  let active = "";
  for (const chunk of chunks) {
    if (!chunk.text?.trim()) continue;
    const firstLine = chunk.text.trim().split("\n")[0].replace(/^\s*(?:\d+(?:\.\d+)*[.\s]+)\s*/, "");
    const metadataHeading = chunk.section?.trim();
    active = (metadataHeading && metadataHeading.length <= 96 ? metadataHeading : "") || (knownHeading.test(firstLine) ? firstLine.replace(/[:.]$/, "") : active);
    const name = active || "Unlabeled text";
    const previous = groups.at(-1);
    if (previous?.name === name) previous.chunks.push(chunk);
    else groups.push({ name, chunks: [chunk] });
  }
  return groups.map(({ name, chunks: group }) => {
    const first = group[0];
    return {
      id: String(first.chunk_index), name, detected: name !== "Unlabeled text", page: first.page_number,
      passage: first.text.slice(0, 650), words: group.reduce((sum, chunk) => sum + countWords(chunk.text), 0),
      ...traceDescription(name),
    };
  });
}

export function countWords(text: string) {
  return text.trim() ? text.trim().split(/\s+/u).length : 0;
}
export function snapshot(project: Project): Version {
  return { id: crypto.randomUUID(), date: new Date().toISOString(), title: project.title, sections: project.sections.map(section => ({ ...section })), claims: project.claims.map(claim => ({ ...claim })) };
}
export function restore(project: Project, version: Version): Project {
  const sections = version.sections.map(section => ({ ...section }));
  return {
    ...project, title: version.title, sections, current: sections[0]?.id ?? "",
    claims: (version.claims ?? project.claims).map(claim => {
      const sectionPresent = !claim.sectionId || sections.some(section => section.id === claim.sectionId && section.body.includes(claim.text));
      return { ...claim, status: sectionPresent && (!claim.sourceId || project.approved.includes(claim.sourceId)) ? claim.status : "Not checked" };
    }),
    versions: [snapshot(project), ...project.versions],
  };
}
export function changeStep(project: Project, delta: number): Project {
  return { ...project, step: Math.max(0, Math.min(steps[project.mode].length - 1, project.step + delta)) };
}
export function storageKey(owner: string) {
  return `citewise-studio:v1:${owner}`;
}
export function readProjects(value: string | null): Project[] {
  if (!value) return [];
  const projects: unknown = JSON.parse(value);
  if (!Array.isArray(projects) || projects.some(project => {
    if (!project || (project.mode !== "new" && project.mode !== "similar")) return true;
    const mode: Mode = project.mode;
    return !Number.isInteger(project.step) || project.step < 0 || project.step >= steps[mode].length ||
      ["id", "updated", "title", "topic", "current", "paperType"].some(key => typeof project[key] !== "string") ||
      ["sections", "approved", "candidates", "trace", "followed", "gaps", "claims", "suggestions", "versions"].some(key => !Array.isArray(project[key])) ||
      project.sections.some((section: Section | null) => !section || [section.id, section.title, section.body].some(field => typeof field !== "string")) ||
      !project.ratings || typeof project.ratings !== "object";
  })) throw new Error("invalid_studio_storage");
  return projects;
}
export function safeUrl(value: string) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}
export function cite(source: Source) {
  return ` [@source-${source.id}]`;
}
export function claimCanSave(claim: Claim, approved: string[]) {
  if (claim.status === "Not checked" || claim.status === "Unsupported") return true;
  return approved.includes(claim.sourceId) && Boolean(claim.passage.trim() && claim.locator.trim());
}

export const assistantTasks = ["Draft section", "Explain selected text", "Improve writing", "Find related sources", "Compare research papers", "Identify missing evidence", "Suggest a revision", "Check claims and citations", "Ask about selected text"] as const;
export function assistantTaskFor(text: string, fallback: typeof assistantTasks[number]): typeof assistantTasks[number] {
  if (/citation|reference check/i.test(text)) return "Check claims and citations";
  if (/compar|differences between/i.test(text)) return "Compare research papers";
  if (/missing|what else|evidence gap/i.test(text)) return "Identify missing evidence";
  if (/improve|edit|revise|rewrite/i.test(text)) return "Improve writing";
  if (/explain|what does|what is/i.test(text)) return "Explain selected text";
  return fallback;
}

const prompts: Record<typeof assistantTasks[number], string> = {
  "Draft section": "[State the section objective and identify the evidence it needs.]",
  "Explain selected text": "[Define the key term, then explain its role using an approved source.]",
  "Improve writing": "[State the main point first. Separate the evidence and explain how it supports the point.]",
  "Find related sources": "[Search for studies that address the same objective and report how their evidence was collected.]",
  "Compare research papers": "[Compare the research questions, evidence, and limitations of the approved sources.]",
  "Identify missing evidence": "[Identify the claim that needs support and specify the observation or source that would test it.]",
  "Suggest a revision": "[Rewrite this paragraph around one claim, then cite the passage that supports it.]",
  "Check claims and citations": "[Open the original source and check whether it supports the whole claim, part of it, or conflicts with it.]",
  "Ask about selected text": "[Turn your question into a specific claim and locate the passage that could answer it.]",
};
export function mockSuggestion(task: typeof assistantTasks[number], sectionId: string): Suggestion {
  return { id: crypto.randomUUID(), task, text: prompts[task], sectionId, state: "pending" };
}
export function hasUnresolvedDraftClaims(suggestion: Suggestion) {
  if (suggestion.preview?.provider === "CiteWise") {
    // Assistant drafts are checked in the final verification pass; only known problems block insertion.
    return suggestion.preview.claims.some(claim => (claim.status === "Unsupported" || claim.status === "Conflicting") &&
      suggestion.text.includes(claim.text));
  }
  if (suggestion.preview?.provider === "Groq" || suggestion.preview?.provider === "Ollama") {
    return suggestion.text.trim() !== suggestion.preview.text.trim()
      || !suggestion.preview.claims.length
      || suggestion.preview.claims.some(claim => claim.status !== "Supported" || !claim.supporting_quote);
  }
  if (suggestion.preview?.provider === "PaperOrchestra" && suggestion.text.trim() !== suggestion.preview.text.trim()) return true;
  return suggestion.preview?.claims.some(claim =>
    (claim.status === "Unsupported" || claim.status === "Conflicting") && suggestion.text.includes(claim.text)) ?? false;
}
export function hasWithdrawnDraftSources(project: Project, suggestion: Suggestion) {
  return suggestion.preview?.claims.some(claim => claim.source_id && suggestion.text.includes(claim.text) &&
    !project.approved.includes(claim.source_id)) ?? false;
}

export function reviewSuggestion(project: Project, id: string, state: "inserted" | "dismissed", replaceSelection = false): Partial<Project> | null {
  const suggestion = project.suggestions.find(item => item.id === id);
  if (!suggestion || suggestion.state !== "pending") return null;
  const section = project.sections.find(item => item.id === suggestion.sectionId);
  if (state === "inserted" && (!section || !suggestion.text.trim() || hasUnresolvedDraftClaims(suggestion) || hasWithdrawnDraftSources(project, suggestion))) return null;
  const selection = suggestion.selection;
  if (replaceSelection && (!section || !selection?.text || section.body.slice(selection.start, selection.end) !== selection.text)) return null;
  const traces: Claim[] = state === "inserted" ? (suggestion.preview?.claims ?? [])
    .filter(claim => suggestion.text.includes(claim.text))
    .map(claim => {
      const evidence = suggestion.preview?.evidence.find(item => item.id === claim.passage_id &&
        item.source_id === claim.source_id && project.approved.includes(item.source_id));
      return {
        id: crypto.randomUUID(), text: claim.text, sourceId: evidence?.source_id ?? "",
        locator: evidence ? String(evidence.page || evidence.section || "") : "",
        passage: evidence ? claim.supporting_quote ?? evidence.text : "", status: evidence ? claim.status : "Not checked",
        passageId: evidence?.id, identity: evidence?.identity, sectionId: suggestion.sectionId, contextVersion: suggestion.preview?.project_version,
        sourceFormat: evidence?.source_format, evidenceVersion: evidence?.version,
      };
    }) : [];
  if (state === "dismissed" || !section) {
    return { suggestions: project.suggestions.map(item => item.id === id ? { ...item, state } : item) };
  }
  // Citations stay in the claim mappings; the manuscript text remains clean.
  const text = suggestion.text;
  const body = replaceSelection && selection
    ? section.body.slice(0, selection.start) + text + section.body.slice(selection.end)
    : [section.body, text].filter(Boolean).join("\n\n");
  return {
    sections: project.sections.map(item => item.id === section.id ? { ...item, body } : item),
    versions: [snapshot(project), ...project.versions],
    claims: [...project.claims.map(claim => claim.sectionId === section.id && !body.includes(claim.text)
      ? { ...claim, status: "Not checked" as const } : claim), ...traces],
    suggestions: project.suggestions.map(item => item.id === id ? { ...item, state } : item),
  };
}

export function studioLog(stage: string, state: string, operation: string, request = operation, counts: Record<string, number> = {}, labels: { provider?: "local mock"; model?: "none" } = {}) {
  if (typeof import.meta.env !== "undefined" && import.meta.env.DEV) {
    console.info(`[Research Studio] ${stage}`, { timestamp: new Date().toISOString(), state, operation_id: operation, request_id: request, ...counts, ...labels });
  }
}

const markdownCell = (value: string) => value.replace(/\|/g, "\\|").replace(/\s+/g, " ").trim();

export function manuscriptMarkdown(project: Project, disclosure = "") {
  const lines = [`# ${project.title.trim() || project.topic.trim() || "Untitled paper"}`];
  if (project.verification?.status === "incomplete") {
    lines.push("", "> DRAFT: final evidence verification is incomplete. Review before submission.");
  }
  const tables = (project.tables ?? []).filter(table => table.accepted && table.columns.length >= 2);
  const comparative = project.sections.map(section => /comparative analysis|comparison/i.test(section.title)).lastIndexOf(true);
  const tableAfter = comparative >= 0 ? comparative : project.sections.length - 1;
  const approved = project.candidates.filter(source => project.approved.includes(source.id));
  const cited = new Map<string, number>();
  for (const section of project.sections) {
    const body = section.body.replace(/\[@source-([^\]\n]+)\]/g, (marker, id: string) => {
      if (!approved.some(source => source.id === id)) return marker;
      if (!cited.has(id)) cited.set(id, cited.size + 1);
      return `[${cited.get(id)}]`;
    });
    lines.push("", `## ${section.title || "Untitled section"}`, "", body);
    if (project.sections.indexOf(section) === tableAfter) {
      tables.forEach((table, index) => lines.push("", `**Table ${index + 1}. ${table.title}.** ${table.caption}`, "",
        `| ${table.columns.map(markdownCell).join(" | ")} |`, `| ${table.columns.map(() => "---").join(" | ")} |`,
        ...table.rows.map(row => `| ${row.map(markdownCell).join(" | ")} |`)));
    }
  }
  if (disclosure.trim()) lines.push("", "## AI assistance disclosure", "", disclosure.trim());
  if (cited.size) {
    lines.push("", "## Cited sources", "");
    for (const [id, index] of cited) {
      const source = approved.find(item => item.id === id)!;
      const link = safeUrl(source.url);
      const metadata = [source.title, source.authors, source.date, source.venue, source.doi && `DOI ${source.doi}`].filter(Boolean).join(" · ");
      lines.push(`[${index}] ${metadata}${link ? ` <${link}>` : ""}`);
    }
  }
  return lines.join("\n") + "\n";
}


const MARKER = /\s?\[@source-([^\]\n]+)\]/g;
/** Move legacy inline citation markers into claim mappings so the editor shows clean prose. */
export function migrateInlineCitations(project: Project): Partial<Project> | null {
  if (!project.sections.some(section => section.body.includes("[@source-"))) return null;
  const claims = [...project.claims];
  const sections = project.sections.map(section => {
    if (!section.body.includes("[@source-")) return section;
    for (const match of section.body.matchAll(MARKER)) {
      const before = section.body.slice(0, match.index).replace(MARKER, "");
      const sentence = (before.split(/(?<=[.!?])\s+/).pop() ?? "").trim();
      if (!sentence || claims.some(claim => claim.sectionId === section.id && claim.sourceId === match[1] && claim.text === sentence)) continue;
      claims.push({ id: crypto.randomUUID(), text: sentence, sourceId: match[1], sectionId: section.id, locator: "", passage: "",
        status: "Not checked" });
    }
    return { ...section, body: section.body.replace(MARKER, "").replace(/ +([.,;:])/g, "$1") };
  });
  return { sections, claims };
}

export function sectionStatus(section: Section): { label: string; tone: "empty" | "draft" | "pending" | "verified" | "warning" } {
  if (!section.body.trim()) {
    return section.generated?.state === "insufficient_evidence" ? { label: "Insufficient evidence", tone: "warning" } : { label: "Empty", tone: "empty" };
  }
  switch (section.generated?.state) {
    case "pending_verification": return { label: "Awaiting final review", tone: "pending" };
    case "verified": return { label: "Evidence verified", tone: "verified" };
    case "needs_review": return { label: "Needs your review", tone: "warning" };
    case "insufficient_evidence": return { label: "Needs more evidence", tone: "warning" };
    case "references": return { label: "Built from sources", tone: "verified" };
    case "deterministic": return { label: "Built from your project", tone: "draft" };
    case "author_supplied": return { label: "Your content", tone: "draft" };
    default: return { label: "Written", tone: "draft" };
  }
}
