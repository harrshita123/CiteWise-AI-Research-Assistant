import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const url = new URL("../src/studio/academicDiscovery.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(url, "utf8"), url.pathname);
const { approveSource, discoveryHandoff, discoveryInputs, recommendationSource, stageReferenceSources } =
  await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const project = {
  topic: "  Wetland species  ", problem: "Limited repeat counts", objectives: "Compare survey methods",
  assumptions: "Seasonal effects", unknowns: "Sample coverage", candidates: [], approved: [],
};
const record = {
  id: "doi:10.1234/wetland", paper_id: "library-paper", title: "Wetland sampling", doi: "10.1234/wetland",
  authors: ["Ada Smith"], year: 2024, status: "corroborated_metadata", sources: ["Crossref", "OpenAlex"],
  matches: ["topic"], categories: ["Related methods"], methods: ["survey"],
  abstract: "The article compares survey methods.", landing_url: "https://doi.org/10.1234/wetland",
};

test("automatic discovery supplies planner input and supports older projects without a domain", () => {
  assert.deepEqual(discoveryInputs(project), {
    topic: "Wetland species", problem: "Limited repeat counts", objectives: "Compare survey methods",
    assumptions: "Seasonal effects", unknowns: "Sample coverage", domain: "", keywords: [],
  });
});

test("approving a recommendation preserves citation identity and enriches existing DOI metadata", () => {
  const source = recommendationSource(record);
  const previous = {
    ...project, candidates: [{ id: "manual-source", doi: "10.1234/WETLAND", title: "Wetland sampling" }],
    rejectedSources: [source.id],
  };
  const approval = approveSource(previous, source);
  assert.equal(approval.candidates.length, 1);
  assert.deepEqual(approval.approved, ["manual-source"]);
  assert.equal(approval.candidates[0].paperId, "library-paper");
  assert.deepEqual(approval.rejectedSources, []);
  assert.deepEqual(approval.candidates[0].providers, ["Crossref", "OpenAlex"]);
});

test("the reference and suggested literature enter source review with approval unchanged", () => {
  const reference = { id: "reference-pdf", title: "Wetland sediment retention" };
  const duplicate = { ...record, id: "other-provider", paper_id: undefined };
  const prior = { ...project, approved: ["existing"], candidates: [{ id: "existing" }] };
  const patch = stageReferenceSources(prior, reference, [record, duplicate]);
  assert.deepEqual(patch.candidates.map(source => source.id), ["existing", "reference-pdf", "library-paper"]);
  assert.deepEqual(patch.pendingReferenceSources, ["reference-pdf", "library-paper"]);
  assert.equal(patch.approved, undefined);
  const reviewed = stageReferenceSources({ ...prior, ...patch, approved: ["library-paper"] }, reference, [record]);
  assert.equal(reviewed.candidates.length, 3);
  assert.equal(discoveryInputs({ ...prior, mode: "similar" }).semantic, true);
});

test("gap and outline context uses only approved sources and reports missing abstracts", () => {
  const first = { ...recommendationSource(record), abstract: "Prior studies report conflicting findings." };
  const second = { ...first, id: "second", abstract: "" };
  const unapproved = { ...first, id: "rejected", methods: ["cohort", "survey"] };
  const context = discoveryHandoff({ ...project, approved: [first.id, second.id], candidates: [first, second, unapproved] });
  assert.deepEqual(context.sources.map(item => item.id), [first.id, second.id]);
  assert.deepEqual(context.themes, [["survey", 2]]);
  assert.equal(context.withoutAbstract, 1);
  assert.deepEqual(context.flaggedAbstracts.map(item => item.id), [first.id]);
});

test("stageReferenceSources recognizes the same publication in Library and discovery", () => {
  const existing = {
    id: "owned-uuid", paperId: "owned-uuid", title: "Wetland sampling", authors: "Ada Smith", date: "2024",
    url: "https://doi.org/10.1234/WETLAND", identity: "verified published", provenance: "Library",
  };
  const alias = { ...record, paper_id: undefined, doi: "DOI: 10.1234/wetland" };
  const result = stageReferenceSources({ ...project, candidates: [existing], approved: [existing.id] }, existing, [alias]);
  assert.equal(result.candidates.length, 1);
  assert.equal(result.candidates[0].paperId, "owned-uuid");
  assert.deepEqual(result.pendingReferenceSources, []);
});
