import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const source = new URL("../src/studio/orchestraReview.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(source, "utf8"), source.pathname);
const matrixSource = new URL("../src/studio/reviewMatrix.ts", import.meta.url);
const { code: matrixCode } = await transformWithOxc(await readFile(matrixSource, "utf8"), matrixSource.pathname);
const matrixUrl = `data:text/javascript;base64,${Buffer.from(matrixCode).toString("base64")}`;
const { reviewedRunPatch } = await import(`data:text/javascript;base64,${Buffer.from(code.replace("./reviewMatrix", matrixUrl)).toString("base64")}`);

const project = {
  approved: ["source"], sections: [{ id: "methods", title: "Methods", body: "Author method." }], suggestions: [],
};
const artifact = {
  role: "verify", section: "methods", data: {
    text: "Three sites contributed observations.",
    claims: [{ text: "Three sites contributed observations.", status: "Supported",
      support: [{ alias: "p1", quote: "Observations from three sites." }] }],
    evidence: [{ alias: "p1", id: "passage", source_id: "source", page: null, section: "Methods", source_format: "xml" }],
  },
};
const run = { id: "run", task: "refine", project_version: 1, decision: "accepted", artifacts: [artifact] };

test("accepted runs preserve source locators and queue revisions for a second review", () => {
  const patch = reviewedRunPatch(project, run);
  assert.equal(patch.sections, undefined);
  assert.equal(patch.suggestions[0].state, "pending");
  assert.equal(patch.suggestions[0].selection.text, "Author method.");
  assert.equal(patch.suggestions[0].preview.evidence[0].section, "Methods");
  assert.deepEqual(reviewedRunPatch({ ...project, ...patch }, run), {});
});

test("rejected, unsupported and now-unapproved artifacts cannot enter the editor", () => {
  assert.deepEqual(reviewedRunPatch(project, { ...run, decision: "rejected" }), {});
  assert.deepEqual(reviewedRunPatch({ ...project, approved: [] }, run), {});
  const unsupported = structuredClone(run);
  unsupported.artifacts[0].data.claims[0].status = "Partially supported";
  assert.deepEqual(reviewedRunPatch(project, unsupported), {});
});

test("completed author results stay separate from semantically verified source claims", () => {
  const results = { ...run, task: "manuscript", artifacts: [{
    role: "results", section: "methods", data: { kind: "author_results", text: "Author observation." },
  }] };
  const patch = reviewedRunPatch(project, results);
  assert.equal(patch.suggestions[0].task, "Author-provided results");
  assert.equal(patch.suggestions[0].preview, undefined);
  assert.equal(patch.suggestions[0].state, "pending");
  assert.deepEqual(reviewedRunPatch({ ...project, ...patch }, results), {});
});

test("accepted literature excerpts fill empty cells only for approved sources", () => {
  const matrix = { id: "matrix", task: "matrix", decision: "accepted", artifacts: [{ role: "matrix", data: { cells: [
    { column: "methods", source_id: "source", quote: "Surveyed three sites.", page: 3 },
    { column: "population", source_id: "source", quote: "Observations came from three estuaries.", page: 4 },
    { column: "findings", source_id: "withdrawn", quote: "An inaccessible passage.", page: 2 },
  ] } }] };
  const patch = reviewedRunPatch(project, matrix);
  assert.equal(patch.literatureReview.notes.source.methods, "“Surveyed three sites.” · Page 3");
  assert.equal(patch.literatureReview.notes.source.population, "“Observations came from three estuaries.” · Page 4");
  assert.equal(patch.literatureReview.columns.find(column => column.id === "population").label, "Dataset or population");
  assert.equal(patch.literatureReview.notes.withdrawn, undefined);
  assert.deepEqual(reviewedRunPatch({ ...project, ...patch }, matrix), {});
});

test("accepted outlines replace empty headings while retaining authored sections", () => {
  const outline = { ...run, task: "outline", artifacts: [{
    role: "outline", data: { section_plan: [{ title: "" }, { title: "Methods" }, { title: " methods " }, { title: "References" }] },
  }] };
  const empty = { ...project, current: "obsolete", sections: [{ id: "methods", title: "Methods", body: "" }] };
  const applied = reviewedRunPatch(empty, outline);
  assert.deepEqual(applied.sections.map(section => section.title), ["Methods", "References"]);
  assert.equal(applied.current, "methods");
  assert.equal(reviewedRunPatch(project, outline).sections, undefined);
});
