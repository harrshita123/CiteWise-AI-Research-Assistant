/** Local HTTP-contract adapter for the unmodified CiteWise screens. */
import type { Paper } from "../services/papersApi";
import type { AskResult, Conversation, SavedMessage } from "../services/researchApi";
import type { Recommendation } from "../studio/academicDiscovery";
import type { Project, Source } from "../studio/model";
import type { OrchestraRun } from "../studio/orchestraApi";
import { asset, demoUser, fixtures, read, record, store, topicKey, type StoredRun } from "./localState";
import questions from "./questions.json";
import { manuscriptReadiness } from "../studio/sectionConfidence";
import { localPdfs } from "./pdfs";

const sampleId = "neves-2022";
const sampleTitle = "Are most published research findings false in a continuous universe?";
const stamp = () => new Date().toISOString();
const sample: Paper = {
  id: sampleId, filename: "Neves et al. (2022) — Continuous universe.pdf", status: "ready",
  page_count: 18, chunk_count: 89, embedding_model: "all-MiniLM-L6-v2", embedding_dimensions: 384,
  created_at: "2026-11-26T00:00:00Z", error: null,
  publication_identity: { title: sampleTitle, status: "verified_published", demo_sample: true,
    authors: ["Kleber Neves", "Pedro B. Tan", "Olavo B. Amaral"], year: 2022, venue: "PLOS ONE",
    abstract: "The authors model continuous distributions of effect sizes to examine how selective publication, bias, statistical power and the prevalence of true effects affect the credibility of published findings.",
    doi: "10.1371/journal.pone.0277935", source: "PLOS ONE publisher record",
    source_url: "https://doi.org/10.1371/journal.pone.0277935" },
};

type Chunk = { chunk_index: number; page_number: number; content_hash: string; text: string };
type Fixture = Awaited<ReturnType<typeof fixtures>>[number];
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const error = (detail: string, status = 422) => json({ detail }, status);
const unsupported = "CiteWise could not replay this action. It has no prepared result in this demo.";
const numeric = {
  question: "How many published findings were used per simulation?", page: 14, kind: "findings",
  excerpt: "Each point corresponds to a simulation of 5,000 published findings.",
  answer: "Each simulation used 5,000 published findings.",
};
const examples = [...questions, numeric];
const externalQuestion = "Where did Goodman and Greenland disagree with Ioannidis in the 2007 exchange?";
const external = [{
  id: "e1", title: "Why Most Published Research Findings Are False: Problems in the Analysis",
  url: "https://doi.org/10.1371/journal.pmed.0040168", publisher: "PLOS Medicine",
  author: "Steven Goodman and Sander Greenland", published_date: "2007-04-24", verified_publication_date: "2007-04-24",
  excerpt: "the model employed cannot be considered a proof that most published claims are untrue",
}, {
  id: "e2", title: "Why Most Published Research Findings Are False: Author's Reply to Goodman and Greenland",
  url: "https://doi.org/10.1371/journal.pmed.0040215", publisher: "PLOS Medicine",
  author: "John P. A. Ioannidis", published_date: "2007-06-26", verified_publication_date: "2007-06-26",
  excerpt: "there is a wide credibility gradient (0.1% to 85%) for different research designs and settings.",
}];
const recommendations = [...examples, { question: externalQuestion, page: null, kind: "paper" }].map((item, index) => ({
  id: `qa-${index}`, text: item.question, recommendation_type: item.kind, page_number: item.page, chunk_index: null,
}));
const resolveAlias = (path: string) => path.split("/").filter(Boolean).map(decodeURIComponent);

function prepared(project: Project, data: Fixture[]) {
  return data.find(item => topicKey(item.project.topic) === topicKey(project.topic));
}
function recommendation(source: Source): Recommendation {
  return { id: source.id, paper_id: source.paperId, title: source.title, authors: source.authors.split(", "),
    year: Number(source.date.match(/\d{4}/)?.[0]) || null, venue: source.venue, doi: source.doi,
    landing_url: source.url, abstract: source.abstract, sources: source.providers ?? ["Prepared research"],
    status: source.identity || "indexed_record", categories: source.categories ?? ["Topic match"],
    matches: source.matches ?? [], methods: source.methods ?? [], score: 1,
    access: source.paperId ? "library" : source.access, publication_type: source.publicationType };
}
function paperRows(data: Fixture[]): Paper[] {
  return [sample, ...Object.values(localPdfs).filter(entry => entry.paper).map(entry => entry.paper!), ...data.flatMap(({ project }) => project.candidates.filter(source => source.paperId && !localPdfs[source.paperId]).map(source => {
    const checked = project.references?.find(ref => ref.sourceId === source.id)?.verified;
    const quotes = project.claims.filter(claim => claim.sourceId === source.id);
    return { ...sample, id: source.paperId!, filename: source.title + ".pdf", page_count: 0, chunk_count: quotes.length,
      publication_identity: { title: source.title, status: checked ? "verified_published" : "not_verified",
        authors: source.authors.split(", "), venue: source.venue, abstract: source.abstract, doi: source.doi,
        year: Number(source.date.match(/\d{4}/)?.[0]) || null, source: "Saved Studio verification records",
        source_url: source.url } };
  }))];
}
async function getBody(options: RequestInit) {
  return typeof options.body === "string" ? JSON.parse(options.body) : {};
}
function getEvidence(project: Project, allowed: string[]) {
  return project.claims.flatMap((claim, index) => {
    const source = project.candidates.find(row => row.id === claim.sourceId && allowed.includes(row.id));
    if (!source?.paperId || !claim.passage) return [];
    const page = /^\d+$/.test(claim.locator) ? Number(claim.locator) : null;
    return [{ id: `passage-${index}`, sourceId: source.id, paperId: source.paperId,
      page, section: page ? undefined : claim.locator, text: claim.passage }];
  });
}
function replayStep(entry: StoredRun, saved: { project: Project; version: number }, source: Project) {
  const run = entry.run;
  if (run.status !== "running" || Date.now() - entry.started < 450) return false;
  const project = saved.project;
  const batchSize = Math.min(entry.sectionIds.length - entry.applied, Math.max(1, Math.floor((Date.now() - entry.started) / 300)));
  for (let index = 0; index < batchSize; index++) {
  const next = entry.sectionIds[entry.applied++];
  if (next) {
    const target = project.sections.find(section => section.id === next);
    const fixture = source.sections.find(section => section.id === next || topicKey(section.title) === topicKey(target?.title ?? ""));
    if (target && fixture && (run.task !== "manuscript" || !target.body.trim())) {
      const original = project.claims.filter(claim => claim.sectionId === target.id);
      const claims = source.claims.filter(claim => claim.sectionId === fixture.id && (claim.status === "Framing" || project.approved.includes(claim.sourceId)))
        .map(claim => ({ ...claim, sectionId: target.id }));
      const before = target.body;
      const change = run.task !== "verify_manuscript" && run.action !== "review";
      const canRestore = !before.trim() || before === fixture.body || run.action === "regenerate";
      const paragraphs = fixture.body.split(/\n\s*\n/).filter(text => text.trim());
      const additions = paragraphs.filter(text => !before.includes(text.trim()) &&
        claims.some(claim => paragraphs.length > 1 && text.includes(claim.text) && claim.status === "Supported"));
      if (run.action === "expand" && additions.length) {
        project.sectionHistory = { ...project.sectionHistory, [target.id]: [
          ...(project.sectionHistory?.[target.id] ?? []), { runId: run.id, body: before, generated: target.generated, claims: original },
        ] };
        target.body = [before, ...additions].filter(Boolean).join("\n\n");
      }
      if (change && canRestore && run.action !== "expand") {
        project.sectionHistory = { ...project.sectionHistory, [target.id]: [
          ...(project.sectionHistory?.[target.id] ?? []), { runId: run.id, body: before, generated: target.generated, claims: original },
        ] };
        Object.assign(target, { body: fixture.body, generated: fixture.generated });
      }
      const matching = claims.filter(claim => target.body.includes(claim.text));
      for (const claim of original) {
        if ((claim.status === "Framing" || project.approved.includes(claim.sourceId)) && target.body.includes(claim.text) &&
            !matching.some(row => row.text === claim.text && row.sourceId === claim.sourceId)) matching.push({ ...claim, sectionId: target.id });
      }
      project.claims = [...project.claims.filter(claim => claim.sectionId !== target.id), ...matching];
      project.updated = stamp();
      saved.version += 1;
    }
  }
  }
  entry.started = Date.now();
  run.project_version = saved.version;
  run.cursor = entry.applied;
  run.updated = stamp();
  if (entry.applied >= entry.sectionIds.length) {
    run.status = "completed"; run.decision = "accepted";
    if (run.task === "manuscript" || run.task === "verify_manuscript") {
      const original = source.sections.every(row => project.sections.some(s => s.title === row.title && s.body === row.body));
      if (original) {
        const sectionIds = new Map(source.sections.map(row => [row.id, project.sections.find(s => s.title === row.title)!.id]));
        if (source.verification) project.verification = { ...source.verification,
          removed: source.verification.removed.map(row => ({ ...row, sectionId: sectionIds.get(row.sectionId) ?? row.sectionId })),
        };
        if (source.review) project.review = { ...source.review,
          sections: source.review.sections.map(id => sectionIds.get(id) ?? id),
        };
        if (!project.title || topicKey(project.title) === topicKey(project.topic)) project.title = source.title;
        project.tables ??= source.tables;
        project.recordingExport ??= source.recordingExport;
        project.references = source.references?.filter(ref => project.approved.includes(ref.sourceId));
      }
    }
  }
  return true;
}

export async function demoFetch(input: string, options: RequestInit): Promise<Response> {
  if (options.signal?.aborted) throw new DOMException("Aborted", "AbortError");
  const url = new URL(input, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/v1/")) return error(unsupported, 404);
  const [area, ...path] = resolveAlias(url.pathname.slice("/api/v1/".length));
  const method = options.method ?? "GET";
  const [route, child, action, runId, runAction] = path;
  let state = read();
  if (area === "auth") {
    if (route === "demo") {
      if (method === "GET") return json({ demo_mode: true });
      state.signedIn = true; store(state);
      return json({ user: demoUser, paper_id: sampleId });
    }
    if (route === "me") return state.signedIn ? json(demoUser) : error("Enter the demo workspace first.", 401);
    if (route === "logout" && method === "POST") { state.signedIn = false; store(state); return json(null); }
    return error(unsupported);
  }
  if (!state.signedIn) return error("Enter the demo workspace first.", 401);
  if (area === "research") {
    if (route === "capabilities") return json({ answer_generation: true, retry_after_seconds: 0 });
    if (path.includes("recommendations")) {
      const supported = route !== "papers" || child === sampleId;
      return json({ recommendations: supported ? recommendations : [], evidence_source: "index" });
    }
    if (route === "conversations") {
      if (!child) return json(state.conversations);
      const found = state.conversations.find(item => item.id === child);
      if (!found) return error("Conversation unavailable.", 404);
      if (method === "DELETE") { state.conversations = state.conversations.filter(item => item !== found); store(state); return json(null); }
      if (method === "PATCH") {
        const body = await getBody(options);
        for (const key of ["title", "saved", "pinned"] as const) if (typeof body[key] === typeof found[key]) Object.assign(found, { [key]: body[key] });
        store(state); return json(found);
      }
      if (runAction === "feedback") {
        const message = found.messages.find(row => row.id === runId);
        if (!message) return error("Message unavailable.", 404);
        message.feedback = await getBody(options); store(state); return json(message.feedback);
      }
      if (runAction === "verify") return json(found.messages.find(row => row.id === runId));
      return json(found);
    }
    if (route === "ask" || route === "search") {
      const body = await getBody(options);
      const normalized = topicKey(String(body.question ?? ""));
      const item = body.paper_id === sampleId ? examples.find(row => topicKey(row.question) === normalized) : undefined;
      const comparison = body.paper_id === sampleId && normalized === topicKey(externalQuestion);
      const previous = read().conversations.find(row => row.id === body.conversation_id && row.paper_id === sampleId)?.messages;
      const previousMessage = previous?.find(row => row.id === body.reply_to_message_id) ?? previous?.at(-1);
      const followUp = body.paper_id === sampleId && normalized === "why would that threshold matter" &&
        previousMessage && topicKey(previousMessage.question) === topicKey(questions[2].question);
      const responseItem = item ?? (followUp ? questions[4] : undefined);
      const sources = responseItem ? [{ id: "p1", chunk_index: 0, page_number: responseItem.page, content_hash: "prepared-source",
        text: responseItem.excerpt, highlight_text: responseItem.excerpt }] : [];
      if (route === "search") return json({ paper_id: body.paper_id, passages: sources });
      state = read();
      const prior = state.conversations.find(row => row.id === body.conversation_id && row.paper_id === body.paper_id);
      const conversation: Conversation = prior ?? { id: crypto.randomUUID(), paper_id: body.paper_id, paper_filename: body.paper_id === sampleId ? sample.filename : null,
        title: body.question, pinned: false, saved: true, created_at: stamp(), updated_at: stamp(), messages: [] };
      const answer = responseItem ? responseItem.answer + " [p1]" : comparison
        ? "Goodman and Greenland argued that the model could not prove that most published claims are untrue [e1]. Ioannidis emphasized a wide credibility gradient across research designs and settings [e2]."
        : "This question has no prepared answer in the demo. Choose a suggested question to inspect its saved evidence.";
      const message: SavedMessage = { id: crypto.randomUUID(), question: body.question, status: responseItem ? "answered" : comparison ? "partially_supported" : "insufficient_evidence",
        answer, sources, external_sources: comparison ? external : [], created_at: stamp(),
        answer_state: !responseItem && !comparison ? "INSUFFICIENT_EVIDENCE" : null,
        claims: responseItem ? [{ section: "pdf", status: "supported", text: responseItem.answer, supporting: [{ source_id: "p1", quote: responseItem.excerpt }] }] : [] };
      conversation.messages.push(message); conversation.updated_at = stamp();
      if (!prior) state.conversations.unshift(conversation);
      store(state);
      const result: AskResult = { ...message, paper_id: body.paper_id, request_id: body.request_id,
        conversation_id: conversation.id, message_id: message.id };
      return json(result);
    }
    return error(unsupported, 404);
  }
  if (area === "papers" && !route && method === "POST") {
    const file = options.body instanceof FormData && options.body.get("file");
    if (!(file instanceof File) || file.size > 8_000_000) return error("Live document processing is unavailable. Choose an exact copy of a prepared Library PDF.");
    const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer())), v => v.toString(16).padStart(2, "0")).join("");
    const matched = Object.entries(localPdfs).find(([, row]) => row.sha256 === hash);
    if (!matched) return error("This PDF is outside the prepared dataset. Live document processing is unavailable in demo mode.");
    state = read(); state.hiddenPapers = state.hiddenPapers.filter(id => id !== matched[0]); store(state);
    const paper = matched[1].paper ?? sample;
    return json({ paper, extracted_metadata: paper.publication_identity, chunks: [], duplicate: true }, 200);
  }
  if (area === "papers" && (!route || route === "summary")) {
    const papers = [sample, ...Object.values(localPdfs).filter(entry => entry.paper).map(entry => entry.paper!)].filter(row => !state.hiddenPapers.includes(row.id));
    if (route === "summary") return json({ total: papers.length, ready: papers.length, processing: 0, failed: 0 });
    if (url.searchParams.get("status") && url.searchParams.get("status") !== "ready") return json([]);
    return json(papers.slice(Number(url.searchParams.get("offset") ?? 0), Number(url.searchParams.get("offset") ?? 0) + Number(url.searchParams.get("limit") ?? 25)));
  }

  const data = area === "papers" && localPdfs[route] ? [] : await fixtures();
  state = read();
  if (area === "papers") {
    const paper = paperRows(data).find(row => row.id === route && !state.hiddenPapers.includes(row.id));
    if (!paper) return error("Prepared paper unavailable.", 404);
    if (method === "DELETE") { state.hiddenPapers.push(paper.id); store(state); return json(null); }
    if (child === "verification") return error("This demo uses the saved publication record. Live checking is unavailable.");
    if (child === "structure") {
      if (paper.id !== sampleId) {
        const publication = paper.publication_identity;
        if (!localPdfs[paper.id] || !publication?.abstract) return error(unsupported);
        return json({ title: publication.title, authors: publication.authors, venue: publication.venue,
          page_count: paper.page_count, readable_pages: 1, unreadable_pages: [], partial: true,
          sections: [{ id: "abstract", name: "Abstract", page: 1, kind: "heading", confidence: "clear",
            excerpt: publication.abstract, words: publication.abstract.split(/\s+/).length }],
          diagnostics: { multi_column_pages: 0, classifications: {}, truncated: true } });
      }
      return json({ title: sampleTitle, authors: sample.publication_identity?.authors, venue: "PLOS ONE",
        page_count: 18, readable_pages: 18, unreadable_pages: [], partial: false,
        sections: [{ id: "method", name: "Simulation and modeling", page: 2, kind: "heading", confidence: "clear",
          excerpt: questions[1].excerpt, words: questions[1].excerpt.split(" ").length }],
        diagnostics: { multi_column_pages: 0, classifications: {}, truncated: false } });
    }
    const chunks = paper.id === sampleId && url.searchParams.get("include_chunks") !== "false"
      ? await asset<Chunk[]>("sample-chunks-v2.json") : [];
    const offset = Number(url.searchParams.get("chunk_offset") ?? 0);
    return json({ paper, extracted_metadata: paper.publication_identity,
      chunks: chunks.slice(offset, offset + Number(url.searchParams.get("chunk_limit") ?? 10)) });
  }
  if (area === "discovery") {
    const body = await getBody(options);
    const fixture = data.find(item => topicKey(item.project.topic) === topicKey(String(body.topic ?? "")));
    return json({ results: fixture && (body.page ?? 1) === 1 ? fixture.project.candidates.map(recommendation) : [],
      provider_errors: {}, dispatch_count: 0, has_more: false, request_id: "local-demo", operation_id: "local-demo" });
  }
  if (area !== "studio" || route !== "projects") return error(unsupported, 404);
  if (!child) {
    if (!state.seeded) {
      state.seeded = true;
      state.projects = data.map(item => record(structuredClone(item.project), 1));
      state.scenario = Object.fromEntries(data.map(item => [item.project.id, item.kind])); store(state);
    }
    const offset = Number(url.searchParams.get("offset") ?? 0);
    return json(state.projects.slice(offset, offset + Number(url.searchParams.get("limit") ?? 25)));
  }
  if (child === "orchestra" && action === "capabilities") return json({ upstream: "Prepared data", model_transport: true, pdf_export: true, model_provider: "Prepared data" });
  if (child === "reference-topics") {
    const match = data.find(item => item.project.mode === "similar" && action === item.project.reference?.paperId);
    if (!match) return error(unsupported);
    const project = match.project;
    return json({ directions: [{ id: match.kind, topic: project.topic,
      relevance: "Compare the selected review’s broader mental health evidence with a depression-focused review.",
      gap: "Measurement and usage patterns to distinguish in future longitudinal studies", gap_status: "potential",
      approach: project.direction || project.objectives, contribution: project.contribution,
      evidence_limitations: "A narrative comparison of two source reviews, without pooling primary studies.",
      paperType: project.paperType, evidence: getEvidence(project, [action]).slice(0, 2).map(row => ({
        title: project.reference?.title, kind: "Source excerpt", page: row.page, text: row.text,
      })), sources: project.candidates.map(recommendation) }],
      literature: project.candidates.map(recommendation), ranking: "complete", literature_count: project.candidates.length,
      provider_errors: {}, dispatch_count: 0, origin: "prepared" });
  }
  const saved = state.projects.find(item => item.project.id === child);
  const body = await getBody(options);
  state = read();
  const current = state.projects.find(item => item.project.id === child);
  if (action === "save" && method === "POST") {
    if (body.project?.id !== child || body.version !== (current?.version ?? 0)) return error("A newer project version exists.", 409);
    const version = (current?.version ?? 0) + 1;
    const fixture = prepared(body.project, data);
    if (fixture) state.scenario[child] = fixture.kind;
    state.projects = [record(body.project, version), ...state.projects.filter(row => row.project.id !== child)];
    store(state); return json({ version });
  }
  if (!saved || !current) return error("Prepared project unavailable.", 404);
  const project = current.project;
  const fixture = prepared(project, data);
  const changedDirection = Boolean(fixture && state.scenario[project.id] && ["direction", "objectives", "researchQuestions", "paperType"].some(key => {
    const field = key as "direction" | "objectives" | "researchQuestions" | "paperType";
    const selected = project[field];
    const recorded = fixture.project[field];
    return selected && recorded && topicKey(selected) !== topicKey(recorded) &&
      (field === "paperType" || selected.trim().length > recorded.trim().length + 12);
  }));
  if (!action && method === "DELETE") {
    state.projects = state.projects.filter(row => row.project.id !== child); store(state); return json({ deleted: true });
  }
  if (!action) return json(current);
  if (action === "understand") {
    if (!fixture) return error("AI topic analysis has no prepared result for this topic. You can edit the research brief manually.", 422);
    const p = fixture.project;
    return json({ plan: { domain:p.domain, problem:p.problem, objectives:p.objectives, researchQuestions:p.researchQuestions,
      direction:p.direction, paperType:p.paperType, scope:p.scope ?? "", keywords:p.keywords ?? [] }, model_dispatch_count: 0 });
  }
  if (action === "prepare") {
    if (!fixture || changedDirection) return error("CiteWise could not replay preparation for this changed research direction.");
    const p = fixture.project;
    return json({ plan: { domain:p.domain, problem:p.problem, objectives:p.objectives, direction:p.direction, paperType:p.paperType },
      opportunities: p.gaps.filter(gap => project.approved.includes(gap.sourceId)), outline: p.sections.map(row => row.title),
      matrix: p.literatureReview && { ...p.literatureReview, notes: Object.fromEntries(Object.entries(p.literatureReview.notes).filter(([id]) => project.approved.includes(id))) },
      evidence: getEvidence(p, project.approved), origin: "indexed_evidence_only", model_dispatch_count: 0 });
  }
  if (action === "recover-evidence") {
    const sources = fixture?.project.candidates.filter(row => row.paperId && !project.approved.includes(row.id)) ?? [];
    const indexed = project.candidates.filter(row => row.paperId && project.approved.includes(row.id)).length;
    return json({ indexed_before:indexed, indexed_after:indexed, target:body.target, met_target:false,
      version:current.version, approved:false, attempts:[], sources, coverage:[] });
  }
  if (action === "acquire") return json({ sources: (body.source_ids ?? []).map((id: string) => ({ source_id:id, status:"full_text_unavailable", reason:"unavailable" })) });
  if (action === "visual-suggestions") {
    const approved = project.candidates.filter(source => project.approved.includes(source.id));
    const notes = project.literatureReview?.notes ?? fixture?.project.literatureReview?.notes ?? {};
    const rows = approved.filter(source => notes[source.id]).map(source => [
      source.title, ...["methods", "findings", "limitations"].map(key => notes[source.id][key] || "Not recorded"),
    ]);
    return json({ tables: rows.length > 1 ? [{ id:"recorded-literature", kind:"literature", title:"Literature comparison",
      caption:"Comparison using excerpts saved in the literature matrix.", columns:["Source","Methods","Findings","Limitations"], rows }] : [],
      figures: approved.length ? [{ id:"selection", chart:"conceptual", nature:"records", title:"Source selection",
        caption:"Counts from this prepared project’s saved source records.", concepts:[
          `Found: ${project.candidates.length}`, `Approved: ${approved.length}`,
          `Indexed: ${approved.filter(source => source.fullTextStatus === "evidence_indexed" || source.paperId).length}`,
          `Verified references: ${project.references?.filter(ref => ref.verified && project.approved.includes(ref.sourceId)).length ?? 0}`,
        ].join("\n"), x:"", y:"", units:"", data_csv:"", assisted:false }] : [],
      charts_note: "Prepared source counts. Figure files are unavailable for this recording." });
  }
  if (action !== "orchestra") return error(unsupported);
  if (runId === "export") {
    if (!fixture) return error(unsupported);
    const original = fixture.project;
    const acceptedTables = (p: Project) => (p.tables ?? []).filter(table => table.accepted);
    const sameSections = original.sections.length === project.sections.length &&
      original.sections.every((row, index) => row.title === project.sections[index].title && row.body === project.sections[index].body);
    if (!body.original_prepared && (body.venue !== "article" || body.citation_style !== "numeric" || body.figures?.length ||
      JSON.stringify(acceptedTables(project)) !== JSON.stringify(acceptedTables(original)) ||
      !sameSections || project.title !== original.title || body.disclosure !== original.recordingExport?.disclosure ||
      manuscriptReadiness(project).exportEligibility !== "final" ||
      original.references?.some(ref => !project.approved.includes(ref.sourceId)))) {
      return error("Prepared exports are available for the original saved manuscript in General article format with numbered citations. Use Markdown to include your edits.");
    }
    const formats: Record<string, string> = { pdf:"manuscript.pdf",docx:"manuscript.docx",latex:"manuscript.tex",bibtex:"references.bib",archive:"manuscript-source.zip" };
    if (!formats[body.format]) return error(unsupported);
    const response = await fetch(`/demo/${fixture.kind}-${formats[body.format]}`);
    if (!response.ok) return error("The saved export is unavailable.", 404);
    return new Response(await response.arrayBuffer(), { headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/octet-stream",
      "X-CiteWise-Verification": manuscriptReadiness(original).verification.complete ? "complete" : "incomplete",
      "X-CiteWise-Prepared-Artifact": "original",
    } });
  }
  if (runId !== "runs") return error(unsupported, 404);
  const id = path[4];
  const mutate = path[5];
  if (id) {
    const entry = state.runs.find(item => item.projectId === child && item.run.id === id);
    if (!entry) return error("Prepared run unavailable.", 404);
    if (mutate === "cancel") { entry.run.status = "cancelled"; store(state); }
    if (mutate === "retry") { entry.run.status = "running"; entry.started = Date.now(); store(state); }
    if (method === "GET" && fixture && replayStep(entry, current, fixture.project)) store(state);
    return json(entry.run);
  }
  if (method === "GET") return json(state.runs.filter(item => item.projectId === child).map(item => item.run).reverse());
  if (!fixture || changedDirection || !["manuscript", "section_action", "verify_manuscript"].includes(body.task)) return error(unsupported);
  if (body.version !== current.version) return error("Save the current project before replaying.", 409);
  const colliding = state.runs.find(item => item.projectId === child && item.run.status === "running");
  if (colliding) return json(colliding.run);
  if (body.task === "section_action" && !["regenerate", "review", "expand"].includes(body.action)) return error(unsupported);
  const sectionIds = project.sections.filter(section => (body.task === "manuscript" ? !section.body.trim()
    : body.task === "section_action" ? section.id === body.section_id : section.body.trim())
    && fixture.project.sections.some(row => row.title === section.title && row.body.trim())).map(row => row.id);
  if (!sectionIds.length) return error(unsupported);
  if (body.task === "manuscript" && !fixture.project.approved.every(id => project.approved.includes(id)))
    return error("Approve the prepared source set before replaying this manuscript.");
  const run: OrchestraRun = { id: crypto.randomUUID(), project_version:current.version, task:body.task, action:body.action,
    section_id:body.section_id, status:"running", cursor:0, stages:sectionIds.map(() => "section"), stage_sections:sectionIds,
    expected_dispatches:0, dispatches:0, reserved_tokens:0, created:stamp(), updated:stamp() };
  state.runs.push({ run, projectId: child, scenario:fixture.kind, applied:0, sectionIds, started:Date.now() }); store(state);
  return json(run, 202);
}
