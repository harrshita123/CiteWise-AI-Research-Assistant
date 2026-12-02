import type { Project, Source } from "./model";

export type Recommendation = {
  id: string; paper_id?: string; title: string; authors: string[]; year: number | null; doi?: string | null;
  venue?: string | null; abstract?: string | null; landing_url?: string | null; pdf_url?: string | null;
  sources: string[]; status: string; categories: string[]; matches: string[]; methods: string[]; score: number; review_basis?: "title" | "abstract";
  publication_type?: string | null; full_text_grant?: string; relevance_terms?: string[]; relevance_excerpt?: string;
  access?: "library" | "open_pdf" | "arxiv" | "open_access" | "metadata_only";
};
export const ACCESSIBLE = new Set(["library", "open_pdf", "arxiv", "open_access"]);
export const accessLabel: Record<string, string> = {
  // A discovered location is only a possibility until CiteWise has retrieved and indexed the full text.
  library: "In your Library", open_pdf: "Possible open-access PDF", arxiv: "arXiv preprint", open_access: "Possible open-access copy",
  metadata_only: "Metadata only · full text unlikely",
};
export type Discovery = {
  results: Recommendation[];
  provider_errors: Record<string, string>;
  dispatch_count: number;
  has_more: boolean;
  request_id: string;
  operation_id: string;
};

export function discoveryInputs(project: Project) {
  return {
    topic: project.topic.trim(), domain: project.domain?.trim() ?? "", problem: (project.problem || (project.mode === "similar" ? project.contribution : "")).trim(),
    objectives: project.objectives.trim(), assumptions: project.assumptions.trim(), unknowns: project.unknowns.trim(),
    keywords: (project.keywords ?? []).slice(0, 8),
    ...(project.mode === "similar" && { semantic: true }),
  };
}

export function recommendationSource(record: Recommendation): Source {
  return {
    id: record.paper_id ?? record.id, paperId: record.paper_id, title: record.title, authors: record.authors.join(", "),
    date: record.year?.toString() ?? "", url: record.landing_url ?? "", doi: record.doi,
    venue: record.venue, abstract: record.abstract, pdfUrl: record.pdf_url,
    providers: record.sources, identity: record.status.replaceAll("_", " "), provenance: "Academic discovery",
    categories: record.categories, matches: record.matches, methods: record.methods,
    registryId: record.id, publicationType: record.publication_type, fullTextGrant: record.full_text_grant,
    access: record.access ?? (record.paper_id ? "library" : record.pdf_url ? "open_pdf" : undefined),
  };
}

function doiKey(value?: string | null) {
  const doi = value?.trim().toLowerCase().replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/, "");
  return doi?.startsWith("10.") ? doi : undefined;
}

function registryKey(value?: string) {
  return value?.trim().toLowerCase()
    .replace(/^https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\//, "arxiv:")
    .replace(/^https?:\/\/pubmed\.ncbi\.nlm\.nih\.gov\/(\d+)\/?$/, "pmid:$1")
    .replace(/^(arxiv:[\d.]+)(?:v\d+)?(?:\.pdf)?$/, "$1");
}

export function sameSource(first: Source, second: Source) {
  const a = doiKey(first.doi) ?? doiKey(first.url);
  const b = doiKey(second.doi) ?? doiKey(second.url);
  const identifiers = (source: Source) => [source.registryId, source.url].map(registryKey)
    .filter((id): id is string => Boolean(id && /^(?:arxiv|pmid|pmc|openalex):/.test(id)));
  return first.id === second.id || Boolean(first.paperId && first.paperId === second.paperId) ||
    Boolean(a && a === b) || identifiers(first).some(id => identifiers(second).includes(id));
}

export function savedReferenceKey(source: Source) {
  return doiKey(source.doi) ?? doiKey(source.url) ?? registryKey(source.registryId) ?? source.paperId ?? source.id;
}

export function stageReferenceSources(project: Project, reference: Source, records: Recommendation[]): Partial<Project> {
  const candidates = [...project.candidates];
  const pending = new Set(project.pendingReferenceSources ?? []);
  for (const source of [reference, ...records.map(recommendationSource)]) {
    const existing = candidates.find(item => sameSource(item, source));
    const id = existing?.id ?? source.id;
    if (project.rejectedSources?.includes(id) || project.rejectedSources?.includes(source.id)) continue;
    if (!existing) candidates.push(source);
    if (!project.approved.includes(id)) pending.add(id);
  }
  return { candidates, pendingReferenceSources: [...pending] };
}

export function approveSource(project: Project, source: Source): Partial<Project> {
  const existing = project.candidates.find(item => sameSource(item, source));
  const accepted = existing ? { ...existing, ...source, id: existing.id, paperId: source.paperId ?? existing.paperId } : source;
  return {
    candidates: existing ? project.candidates.map(item => item.id === existing.id ? accepted : item) : [...project.candidates, accepted],
    approved: [...new Set([...project.approved, accepted.id])],
    rejectedSources: project.rejectedSources?.filter(id => id !== source.id && id !== accepted.id) ?? [],
  };
}

export function discoveryHandoff(project: Project) {
  const sources = project.candidates.filter(source => project.approved.includes(source.id));
  const themes = new Map<string, number>();
  for (const source of sources) {
    for (const method of new Set(source.methods ?? [])) themes.set(method, (themes.get(method) ?? 0) + 1);
  }
  return {
    sources,
    themes: [...themes.entries()].filter(([, count]) => count > 1).sort((a, b) => b[1] - a[1]),
    flaggedAbstracts: sources.filter(source => /\b(?:conflicting (?:findings|results|evidence)|mixed (?:findings|results|evidence)|inconsistent (?:findings|results|evidence)|contradictory (?:findings|results|evidence))\b/i.test(source.abstract ?? "")),
    withoutAbstract: sources.filter(source => !source.abstract).length,
  };
}
