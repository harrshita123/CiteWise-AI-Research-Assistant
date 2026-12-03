import { manuscriptSources, matchManuscriptSources, missingManuscriptSources } from "../studio/recordingSources";
import { assistantArtifact, reviewExercise } from "./studioAssistant";
/** Local HTTP-contract adapter for the unmodified CiteWise screens. */
import type { Paper } from "../services/papersApi";
import type { AskResult, Conversation, SavedMessage } from "../services/researchApi";
import type { Recommendation } from "../studio/academicDiscovery";
import { createOutline, recordingPreparationKey, type Project, type Source } from "../studio/model";
import type { OrchestraRun } from "../studio/orchestraApi";
import { asset, demoUser, fixtures, read, record, store, topicKey, type StoredRun } from "./localState";
import questions from "./questions.json";
import { manuscriptReadiness } from "../studio/sectionConfidence";
import { localPdfs } from "./pdfs";
import { recoveryByFixture } from "./recoveryFixtures";
import { sameSource } from "../studio/academicDiscovery";
import type { ResearchPreparation } from "../studio/studioApi";

const sampleId = "neves-2022";
const sampleTitle = "Are most published research findings false in a continuous universe?";
const stamp = () => new Date().toISOString();
const sample: Paper = {
  id: sampleId, filename: "Neves et al. (2022) - Continuous universe.pdf", status: "ready",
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
const unsupported = "This action is unavailable in the preview workspace. Choose one of the suggested questions, topics, or papers.";
const resolveAlias = (path: string) => path.split("/").filter(Boolean).map(decodeURIComponent);

function prepared(project: Project, data: Fixture[]) {
  return data.find(({ project: reference }) => reference.mode === project.mode &&
    topicKey(reference.topic) === topicKey(project.topic) &&
    (project.mode !== "similar" || reference.reference?.paperId === project.reference?.paperId));
}
function recommendation(source: Source): Recommendation {
  return { id: source.id, paper_id: source.paperId, title: source.title, authors: source.authors.split(", "),
    year: Number(source.date.match(/\d{4}/)?.[0]) || null, venue: source.venue, doi: source.doi,
    landing_url: source.url, abstract: source.abstract, sources: source.providers ?? ["Prepared research"],
    status: source.identity || "indexed_record", categories: source.categories ?? ["Topic match"],
    matches: source.matches ?? [], methods: source.methods ?? [], score: 1,
    access: source.paperId ? "library" : source.access, publication_type: source.publicationType };
}
function recordedPaper(source: Source, status: string, chunkCount: number): Paper {
  return { id: source.paperId!, filename: source.title, status: source.fullTextStatus === "evidence_indexed" ? "ready" : "needs_review",
    page_count: 0, chunk_count: chunkCount, embedding_model: "", embedding_dimensions: 0,
    created_at: sample.created_at, error: null, publication_identity: {
      title: source.title, status, authors: source.authors.split(", "), venue: source.venue,
      abstract: source.abstract, doi: source.doi, year: Number(source.date.match(/\d{4}/)?.[0]) || null,
      source: "Saved publication record", source_url: source.url,
    } };
}
function paperRows(data: Fixture[]): Paper[] {
  const base = [sample, ...Object.values(localPdfs).filter(entry => entry.paper).map(entry => entry.paper!)];
  return [...base, ...data.flatMap(({ project, kind }) => [
    ...project.candidates.filter(source => source.paperId && !localPdfs[source.paperId]).map(source => {
      const checked = project.references?.some(ref => ref.sourceId === source.id && ref.verified);
      return recordedPaper(source, checked ? source.venue === "arXiv" ? "verified_preprint" : "verified_fulltext" : "not_verified",
        project.claims.filter(claim => claim.sourceId === source.id && claim.passage).length);
    }),
    ...(recoveryByFixture[kind] ?? []).map(row => recordedPaper(row.source, "verified_published", 1)),
  ])];
}

async function getBody(options: RequestInit) {
  return typeof options.body === "string" ? JSON.parse(options.body) : {};
}
function recordedSourceSelection(project: Project) {
  const approved = project.candidates.filter(source => project.approved.includes(source.id));
  return {
    id: "selection", chart: "conceptual", nature: "records", title: "Source selection",
    caption: "Counts from this prepared project’s saved source records.",
    concepts: [
      `Found: ${project.candidates.length}`, `Approved: ${approved.length}`,
      `Indexed: ${approved.filter(source => source.fullTextStatus === "evidence_indexed" || source.paperId).length}`,
      `Verified references: ${project.references?.filter(ref => ref.verified && project.approved.includes(ref.sourceId)).length ?? 0}`,
    ].join("\n"), x: "", y: "", units: "", data_csv: "", assisted: false,
  };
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
function preparedResearch(fixture: Fixture, project: Project): ResearchPreparation {
  const original = fixture.project;
  const approved = project.candidates.filter(row => project.approved.includes(row.id));
  const sourceFor = (source: Source) => approved.find(row => sameSource(source, row));
  const exact = matchManuscriptSources(original.candidates, project);
  const mapped = new Map([...exact].flatMap(([id, approvedId]) => {
    const row = approved.find(item => item.id === approvedId);
    return row?.paperId ? [[id, row] as const] : [];
  }));
  const review = original.literatureReview;
  const notes = Object.fromEntries([...mapped].flatMap(([id, source]) => {
    const extracted = review?.generated?.[id];
    const curated = review?.notes[id];
    return extracted || curated ? [[source.id, { ...extracted, ...curated }]] : [];
  }));
  const evidence: ResearchPreparation["evidence"] = getEvidence(original, [...mapped.keys()]).map(row => ({
    ...row, sourceId: mapped.get(row.sourceId)!.id, paperId: mapped.get(row.sourceId)!.paperId!,
  }));
  for (const prepared of recoveryByFixture[fixture.kind] ?? []) {
    const source = sourceFor(prepared.source);
    if (!source?.paperId) continue;
    notes[source.id] = prepared.comparison;
    evidence.push({ ...prepared.evidence, sourceId: source.id, paperId: source.paperId });
  }
  return {
    plan: { domain: original.domain, problem: original.problem, objectives: original.objectives, direction: original.direction,
      paperType: original.paperType },
    opportunities: original.gaps.filter(gap => mapped.has(gap.sourceId))
      .map(gap => ({ ...gap, sourceId: mapped.get(gap.sourceId)!.id })),
    outline: original.sections.map(row => row.title),
    matrix: review && { columns: review.columns, notes },
    evidence, origin: "indexed_evidence_only",
  };
}

const SECTION_REPLAY_MS = 1000;
const WRITING_REPLAY_MS = 780;

function fixtureSection(source: Project, project: Project, sectionId: string) {
  const target = project.sections.find(section => section.id === sectionId);
  const fixture = source.sections.find(section => section.id === sectionId || topicKey(section.title) === topicKey(target?.title ?? ""));
  return { target, fixture };
}

function replayPreview(entry: StoredRun, project: Project, source: Project): OrchestraRun {
  const { run } = entry;
  const sectionId = entry.sectionIds[entry.applied];
  if (run.status !== "running" || run.task !== "manuscript" || !sectionId) return run;
  if (entry.preparing) return { ...run, recording_context: true };
  const { target, fixture } = fixtureSection(source, project, sectionId);
  if (!fixture || target?.body.trim()) return run;
  const elapsed = Date.now() - entry.started;
  const phase = elapsed >= WRITING_REPLAY_MS ? "checking" : "writing";
  const chunks = fixture.body.match(/\S+\s*/g) ?? [];
  const visible = Math.floor(chunks.length * Math.min(1, Math.max(0, elapsed / WRITING_REPLAY_MS)));
  return { ...run, recording_preview: { sectionId, text: chunks.slice(0, visible).join(""), phase } };
}

function replayStep(entry: StoredRun, saved: { project: Project; version: number }, source: Project, skip = false) {
  const run = entry.run;
  if (run.status === "running" && entry.preparing && !skip) {
    if (Date.now() - entry.started < 350) return false;
    entry.preparing = false;
    entry.started = Date.now();
    return true;
  }
  if (run.status !== "running" || (!skip && Date.now() - entry.started < (run.task === "manuscript" ? SECTION_REPLAY_MS : 450))) return false;
  entry.preparing = false;
  const project = saved.project;
  const required = manuscriptSources(source);
  const sourceIds = matchManuscriptSources(required, project);
  if (run.task === "manuscript" && sourceIds.size !== required.length) {
    Object.assign(run, { status: "failed", reason: "research_context_changed", updated: stamp() });
    return true;
  }
  const batchSize = skip || run.task !== "manuscript" ? entry.sectionIds.length - entry.applied : 1;
  for (let index = 0; index < batchSize; index++) {
    const next = entry.sectionIds[entry.applied++];
    if (next) {
      const { target, fixture } = fixtureSection(source, project, next);
      if (target && fixture && (run.task !== "manuscript" || !target.body.trim())) {
        const original = project.claims.filter(claim => claim.sectionId === target.id);
        const claims = source.claims.filter(claim => claim.sectionId === fixture.id && (claim.status === "Framing" || sourceIds.has(claim.sourceId)))
          .map(claim => ({ ...claim, sectionId: target.id, sourceId: sourceIds.get(claim.sourceId) ?? claim.sourceId }));
        const before = target.body;
        const change = run.task !== "verify_manuscript" && run.action !== "review";
        const canRestore = !before.trim() || (run.action === "regenerate" && before !== fixture.body);
        const paragraphs = fixture.body.split(/\n\s*\n/).filter(text => text.trim());
        const additions = paragraphs.filter(text => !before.includes(text.trim()) &&
          claims.some(claim => paragraphs.length > 1 && text.includes(claim.text) && claim.status === "Supported"));
        if (run.action === "expand" && !additions.length) run.reason = "prepared_expansion_unavailable";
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
        project.references = source.references?.flatMap(ref => {
          const sourceId = sourceIds.get(ref.sourceId);
          return sourceId ? [{ ...ref, sourceId }] : [];
        });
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
    if (route === "me") return state.signedIn ? json(demoUser) : error("Open the workspace first.", 401);
    if (route === "logout" && method === "POST") { state.signedIn = false; store(state); return json(null); }
    return error(unsupported);
  }
  if (!state.signedIn) return error("Open the workspace first.", 401);
  if (area === "research") {
    if (route === "capabilities") return json({ answer_generation: true, retry_after_seconds: 0 });
    if (route === "papers" && action === "recommendations" ||
        route === "conversations" && action === "recommendations") {
      const { preparedRecommendations } = await import("./researchReplay");
      const body = await getBody(options);
      state = read();
      const conversationId = route === "conversations" ? child : body.conversation_id;
      const conversation = state.conversations.find(row => row.id === conversationId);
      if (conversationId && (!conversation || route === "papers" && conversation.paper_id !== child))
        return error("Conversation unavailable.", 404);
      if (route === "conversations" && !conversation?.messages.some(row => row.id === body.message_id))
        return error("Message unavailable.", 404);
      const paperId = route === "papers" ? child : conversation!.paper_id;
      const recommendations = preparedRecommendations(paperId, conversation?.messages ?? [], body.message_id);
      return json({ paper_id: paperId, recommendations, evidence_source: "index",
        status: recommendations.length ? "ready" : "insufficient_evidence" });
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
      const { preparedAnswer } = await import("./researchReplay");
      const filename = body.paper_id === sampleId ? sample.filename : localPdfs[body.paper_id]?.paper?.filename;
      const previous = read().conversations.find(row => row.id === body.conversation_id && row.paper_id === body.paper_id);
      if (body.conversation_id && !previous) return error("Conversation unavailable for this paper.", 404);
      const outcome = await preparedAnswer(body.paper_id, body.question, previous, body.reply_to_message_id,
        route === "ask" && body.allow_external !== false);
      if (route === "search") return json({ paper_id: body.paper_id, passages: outcome.sources });
      state = read();
      const prior = state.conversations.find(row => row.id === body.conversation_id && row.paper_id === body.paper_id);
      if (body.conversation_id && !prior) return error("Conversation unavailable.", 404);
      if (prior) {
        const duplicate = prior.messages.find(row => row.request_id === body.request_id && body.request_id);
        if (duplicate) return json({ ...duplicate, paper_id: body.paper_id, conversation_id: prior.id, message_id: duplicate.id });
      }
      const conversation: Conversation = prior ?? { id: crypto.randomUUID(), paper_id: body.paper_id, paper_filename: filename ?? null,
        title: body.question, pinned: false, saved: true, created_at: stamp(), updated_at: stamp(), messages: [] };
      const message: SavedMessage = { ...outcome, id: crypto.randomUUID(), request_id: body.request_id, question: body.question, created_at: stamp() };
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
    if (!matched) return error("This PDF is not in the preview Library. Choose one of the available papers.");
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
    if (child === "verification") return error("The saved publication record is shown here. A new verification check is unavailable in this workspace.");
    if (child === "structure") {
      if (paper.id !== sampleId) {
        const preparedStructure = localPdfs[paper.id]?.structure;
        if (!preparedStructure) return error("Choose the suggested reference paper to see its structure.");
        return json(await asset(preparedStructure));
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
    if (method === "GET") {
      const query = topicKey(url.searchParams.get("query") ?? "");
      const authorOnly = query.startsWith("author:");
      const terms = query.replace(/^author:\s*/, "").split(/\s+/).filter(Boolean);
      const offset = Math.max(0, Number(url.searchParams.get("offset")) || 0);
      const limit = 10;
      const found = paperRows(data).flatMap(paper => {
        const identity = paper.publication_identity;
        if (!identity?.title || !identity.source_url || !terms.length) return [];
        const authors = (identity.authors ?? []).join(" ");
        const searchable = authorOnly ? authors : [identity.title, authors, identity.doi, identity.abstract].filter(Boolean).join(" ");
        if (!terms.every(term => topicKey(searchable).includes(term))) return [];
        return [{ id: paper.id, title: identity.title, authors: identity.authors ?? [], year: identity.year ?? null,
          venue: identity.venue, doi: identity.doi, landing_url: identity.source_url, pdf_url: localPdfs[paper.id]?.url ?? null,
          status: identity.status, sources: ["Prepared publication record"],
          status_note: paper.status === "ready" && paper.page_count ? "PDF and prepared evidence available" : paper.chunk_count ? "Prepared evidence available" : "Publication metadata available" }];
      });
      const unique = [...new Map(found.map(row => [row.doi ?? row.id, row])).values()];
      return json({ results: unique.slice(offset, offset + limit), provider_errors: {}, offset, limit, has_more: offset + limit < unique.length });
    }
    const body = await getBody(options);
    const fixture = data.find(item => topicKey(item.project.topic) === topicKey(String(body.topic ?? "")));
    return json({ results: fixture && (body.page ?? 1) === 1 ? fixture.project.candidates.map(recommendation) : [],
      provider_errors: {}, dispatch_count: 0, has_more: false, request_id: "local-demo", operation_id: "local-demo" });
  }
  if (area !== "studio" || route !== "projects") return error(unsupported, 404);
  if (!child) {
    if (!state.seeded) {
      state.seeded = true;
      state.projects = data.map(item => {
        const project = structuredClone(item.project);
        project.recordingPreparation = { key: recordingPreparationKey(project), data: preparedResearch(item, project) };
        return record(project, 1);
      });
      state.scenario = Object.fromEntries(data.map(item => [item.project.id, item.kind])); store(state);
    }
    if (!state.reviewExerciseInstalled) {
      const item = data.find(row => row.kind === "social")!;
      const project = reviewExercise(item.project);
      project.recordingPreparation = { key: recordingPreparationKey(project), data: preparedResearch(item, project) };
      state.projects.push(record(project, 1));
      state.scenario[project.id] = item.kind;
      state.reviewExerciseInstalled = true;
      store(state);
    }
    const offset = Number(url.searchParams.get("offset") ?? 0);
    return json(state.projects.slice(offset, offset + Number(url.searchParams.get("limit") ?? 25)));
  }
  if (child === "recording-options") return json({
    topics: data.filter(({project}) => project.mode === "new").map(({project}) => project.topic),
    references: data.flatMap(({project}) => project.reference?.paperId ? [project.reference.paperId] : []),
    publications: paperRows(data),
    manuscripts: data.map(({ project }) => ({
      topic: project.topic, mode: project.mode, referenceId: project.reference?.paperId, sources: manuscriptSources(project),
    })),
  });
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
    if (!fixture) return error("Choose a suggested topic for an analyzed brief, or edit the research brief manually.", 422);
    const p = fixture.project;
    return json({ plan: { domain:p.domain, problem:p.problem, objectives:p.objectives, researchQuestions:p.researchQuestions,
      direction:p.direction, paperType:p.paperType, scope:p.scope ?? "", keywords:p.keywords ?? [] }, model_dispatch_count: 0 });
  }
  if (action === "prepare") {
    if (!fixture || changedDirection) return error("The available evidence does not cover this research direction. Choose a suggested direction to continue.");
    return json(preparedResearch(fixture, project));
  }
  if (action === "recover-evidence") {
    if (body.version !== current.version) return error("Save the current project before recovering evidence.", 409);
    const indexed = project.candidates.filter(row => row.paperId && row.fullTextStatus !== "full_text_unavailable" &&
      project.approved.includes(row.id)).length;
    const pool = fixture && !changedDirection ? recoveryByFixture[fixture.kind] ?? [] : [];
    const alreadyApproved = project.candidates.filter(source => project.approved.includes(source.id) && source.paperId);
    const sources = pool.map(row => row.source).filter(source => !alreadyApproved.some(row => sameSource(row, source))
      && !project.candidates.some(row => sameSource(row, source) && project.rejectedSources?.includes(row.id)));
    // Let the existing progress indicator render once while the prepared results are replayed.
    if (sources.length) await new Promise(resolve => setTimeout(resolve, 625));
    const after = indexed + sources.length;
    return json({ indexed_before: indexed, indexed_after: after, target: body.target, met_target: after >= body.target,
      version: current.version, approved: false,
      attempts: sources.map(source => ({ title: source.title, doi: source.doi, status: "evidence_indexed" })),
      sources, coverage: [] });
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
      figures: fixture && !changedDirection && !missingManuscriptSources(manuscriptSources(fixture.project), project).length
        ? [recordedSourceSelection(fixture.project)] : [],
      matrix: fixture && !changedDirection ? preparedResearch(fixture, project).matrix : undefined,
      charts_note: "The source-selection diagram shows the source set saved with this manuscript. Additional research sources remain in the Research stage." });
  }
  if (action !== "orchestra") return error(unsupported);
  if (runId === "export") {
    if (!fixture) return error(unsupported);
    const original = fixture.project;
    const acceptedTables = (p: Project) => (p.tables ?? []).filter(table => table.accepted);
    const sameSections = original.sections.length === project.sections.length &&
      original.sections.every((row, index) => row.title === project.sections[index].title && row.body === project.sections[index].body);
    const selectedFigures: string[] = body.original_prepared ? [] : (body.figures ?? []);
    const hasPreparedFigure = selectedFigures.length === 1 && state.runs.some(({projectId, scenario, run}) =>
      projectId === child && scenario === fixture.kind && run.id === selectedFigures[0] && run.task === "figure" && run.decision === "accepted");
    const authorReviewed = !body.original_prepared && project.authorReviewed === true;
    const originalDisclosure = original.recordingExport?.disclosure;
    const expectedDisclosure = authorReviewed
      ? `${originalDisclosure?.trim() ?? ""} The author reviewed and edited the content.`
      : originalDisclosure;
    if (!body.original_prepared && (body.venue !== "article" || body.citation_style !== "numeric" ||
      (selectedFigures.length > 0 && !hasPreparedFigure) ||
      JSON.stringify(acceptedTables(project)) !== JSON.stringify(acceptedTables(original)) ||
      !sameSections || project.title !== original.title || body.disclosure !== expectedDisclosure ||
      manuscriptReadiness(project).exportEligibility !== "final" ||
      missingManuscriptSources(manuscriptSources(original), project).length)) {
      return error("Prepared exports are available for the original saved manuscript in General article format with numbered citations. Use Markdown to include your edits.");
    }
    const formats: Record<string, string> = { pdf:"manuscript.pdf",docx:"manuscript.docx",latex:"manuscript.tex",bibtex:"references.bib",archive:"manuscript-source.zip" };
    if (!formats[body.format]) return error(unsupported);
    const edition = `${fixture.kind}${hasPreparedFigure ? "-with-figure" : ""}${authorReviewed ? "-author-reviewed" : ""}`;
    const response = await fetch(`/demo/${edition}-${formats[body.format]}?edition=4`);
    if (!response.ok) return error("The saved export is unavailable.", 404);
    return new Response(await response.arrayBuffer(), { headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/octet-stream",
      "X-CiteWise-Verification": manuscriptReadiness(original).verification.complete ? "complete" : "incomplete",
      "X-CiteWise-Prepared-Artifact": authorReviewed ? "author-reviewed" : "original",
    } });
  }
  if (runId !== "runs") return error(unsupported, 404);
  const id = path[4];
  const mutate = path[5];
  if (id) {
    const entry = state.runs.find(item => item.projectId === child && item.run.id === id);
    if (!entry) return error("Prepared run unavailable.", 404);
    if (mutate === "review" && entry.run.task === "figure" && method === "POST") {
      if (entry.run.status !== "awaiting_review" || body.version !== current.version ||
        !["accepted", "rejected"].includes(body.decision)) return error("The figure review has changed. Reopen the preview.", 409);
      if (body.decision === "accepted" && state.runs.some(row => row.projectId === child && row.run.task === "figure" && row.run.decision === "accepted")) {
        return error("This prepared figure is already included.", 409);
      }
      entry.run.decision = body.decision;
      entry.run.status = "completed";
      store(state);
      return json(entry.run);
    }
    if (mutate === "review" && entry.run.task === "refine" && method === "POST") {
      if (entry.run.status !== "awaiting_review" || body.version !== current.version ||
        !["accepted", "rejected"].includes(body.decision)) return error("The preview changed. Open a new preview.", 409);
      Object.assign(entry.run, { decision: body.decision, status: "completed", updated: stamp() });
      store(state);
      return json(entry.run);
    }
    if (mutate === "cancel" && entry.run.status === "running") {
      Object.assign(entry.run, { status: "cancelled", updated: stamp() });
      store(state);
    }
    if (mutate === "retry" && ["failed", "cancelled"].includes(entry.run.status)) {
      Object.assign(entry.run, { status: "running", reason: undefined, updated: stamp() });
      entry.started = Date.now();
      store(state);
    }
    if (mutate === "skip_animation" && method === "POST" && fixture && entry.run.task === "manuscript") {
      if (replayStep(entry, current, fixture.project, true)) store(state);
      return json(entry.run);
    }
    if (method === "GET" && fixture && replayStep(entry, current, fixture.project)) store(state);
    return json(fixture ? replayPreview(entry, project, fixture.project) : entry.run);
  }
  if (method === "GET") return json(state.runs.filter(item => item.projectId === child).map(item => item.run).reverse());
  if (body.task === "figure") {
    if (!fixture || changedDirection || body.version !== current.version) return error(unsupported);
    const figure = recordedSourceSelection(fixture.project);
    const fields = ["chart", "title", "caption", "concepts", "assisted"] as const;
    if (missingManuscriptSources(manuscriptSources(fixture.project), project).length)
      return error("Approve the manuscript’s required sources in Research before including this diagram.");
    if (fields.some(key => body.figure?.[key] !== figure[key])) {
      return error("Select the suggested Source selection diagram to preview its saved counts and caption.");
    }
    const existing = state.runs.find(row => row.projectId === child && row.scenario === fixture.kind &&
      row.run.task === "figure" && row.run.decision !== "rejected");
    if (existing) return json(existing.run);
    const run: OrchestraRun = { id: crypto.randomUUID(), project_version: current.version, task: "figure",
      status: "awaiting_review", cursor: 1, stages: ["figure"], expected_dispatches: 0, dispatches: 0, reserved_tokens: 0,
      created: stamp(), artifacts: [{ role: "figure", section: null, data: { kind: "figure", title: figure.title,
        caption: figure.caption, image_url: `/demo/${fixture.kind}-source-selection.png` } }],
    };
    state.runs.push({ run, projectId: child, scenario: fixture.kind, applied: 0, sectionIds: [], started: Date.now() });
    store(state);
    return json(run, 202);
  }
  if (fixture && ["assist", "refine"].includes(body.task)) {
    if (body.version !== current.version) return error("Save the current section before asking the assistant.", 409);
    const section = project.sections.find(row => row.id === body.section_id);
    if (!section) return error("Choose a section in the manuscript.");
    const artifact = assistantArtifact(fixture.kind, fixture.project, project, section, body.recording_action,
      body.instructions ?? "", body.recording_selection ?? "");
    if (typeof artifact === "string") return error(artifact);
    const run: OrchestraRun = { id: crypto.randomUUID(), task: body.task, section_id: section.id, project_version: current.version,
      status: body.task === "refine" ? "awaiting_review" : "completed", cursor: 1, stages: [body.task],
      expected_dispatches: 0, dispatches: 0, reserved_tokens: 0, created: stamp(), artifacts: [artifact] };
    if (body.task === "refine") {
      state.runs.push({ run, projectId: child, scenario: fixture.kind, applied: 0, sectionIds: [], started: Date.now() });
      store(state);
    }
    return json(run);
  }
  if (!["manuscript", "section_action", "verify_manuscript"].includes(body.task)) return error(unsupported);
  if (!fixture) return error("This project has no matching prepared manuscript. Open a supported research topic or reference paper in Research Studio.");
  if (changedDirection) return error("The research brief differs from the prepared manuscript. Review the topic, paper type and direction in Understand.");
  if (body.version !== current.version) return error("Save the current project before replaying.", 409);
  const colliding = state.runs.find(item => item.projectId === child && item.run.status === "running");
  if (colliding) return json(colliding.run);
  if (body.task === "section_action" && body.action === "improve")
    return error("No reviewed rewrite is available for this section. You can edit it or restore the saved version.");
  if (body.task === "section_action" && !["regenerate", "review", "expand"].includes(body.action)) return error(unsupported);
  if (body.task === "section_action" && body.action === "regenerate" && !body.replace) {
    const { target, fixture: original } = fixtureSection(fixture.project, project, body.section_id);
    if (target?.body.trim() && target.body !== original?.body)
      return error("Confirm replacement before restoring the prepared section.", 409);
  }
  const writing = body.task === "manuscript";
  if (writing) {
    const missing = missingManuscriptSources(manuscriptSources(fixture.project), project);
    if (missing.length) return error(`In Research, approve the required prepared sources: ${missing.map(item => item.title).join("; ")}.`, 409);
  }
  // Older saved projects can reach Write with only empty placeholders after approving the sources.
  const restoreOutline = writing && project.sections.every(section =>
    !section.title.trim() && !section.body.trim() && !section.generated &&
    !project.sectionHistory?.[section.id]?.length && !project.claims.some(claim => claim.sectionId === section.id));
  const headings = restoreOutline ? fixture.project.sections.map(section => section.title) : undefined;
  const sections = headings ? createOutline({ ...project, preparedOutline: headings }) : project.sections;
  const planned = sections.filter(section => (writing ? !section.body.trim()
    : body.task === "section_action" ? section.id === body.section_id : section.body.trim())
    && fixture.project.sections.some(row => row.title === section.title && row.body.trim()));
  const order = (title: string) => /^references$/i.test(title) ? 3 : /^keywords$/i.test(title) ? 2 : /^abstract$/i.test(title) ? 1 : 0;
  const sectionIds = (writing ? planned.sort((a, b) => order(a.title) - order(b.title)) : planned).map(row => row.id);
  if (!sectionIds.length) return writing
    ? error("No empty sections match the prepared outline. In Research tools, add the missing suggested sections before starting again.")
    : error(unsupported);
  if (headings) {
    Object.assign(project, { sections, preparedOutline: headings, current: sections[0]?.id ?? "", updated: stamp() });
    current.version += 1;
  }
  const run: OrchestraRun = { id: crypto.randomUUID(), project_version:current.version, task:body.task, action:body.action,
    section_id:body.section_id, status:"running", cursor:0, stages:sectionIds.map(() => "section"), stage_sections:sectionIds,
    expected_dispatches:0, dispatches:0, reserved_tokens:0, created:stamp(), updated:stamp() };
  state.runs.push({ run, projectId: child, scenario:fixture.kind, applied:0, sectionIds, started:Date.now(),
    preparing: body.task === "manuscript" }); store(state);
  return json(body.task === "manuscript" ? { ...run, recording_context: true } : run, 202);
}
