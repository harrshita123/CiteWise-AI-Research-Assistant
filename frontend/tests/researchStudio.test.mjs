import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

// Use the existing frontend compiler so the tests also run without Node's TypeScript loader.
const modelFile = new URL("../src/studio/model.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(modelFile, "utf8"), modelFile.pathname);
const {
  assistantTaskFor, changeStep, cite, fullTextNote, claimCanSave, createOutline, createProject, extractTrace, mockSuggestion,
  manuscriptMarkdown, migrateInlineCitations, readProjects, restore, reviewSuggestion, safeUrl, sectionStatus, snapshot,
  stageOf, steps, storageKey, studioStages, suggestedOutline, suggestedType,
} = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("new research resumes its own planning progress and uses the chosen paper type", () => {
  const start = { ...createProject("new"), topic: "River sediment", paperType: "Comparative" };
  assert.equal(changeStep(start, -1).step, 0);
  let project = start;
  for (let i = 1; i < steps.new.length; i++) project = changeStep(project, 1);
  assert.equal(changeStep(project, 1).step, 6);
  assert.equal(changeStep(project, -1).step, 5);
  project.sections = createOutline(project);
  assert.ok(project.sections.some(section => section.title === "Comparison criteria"));
  assert.ok(project.sections.every(section => section.body === ""));
  assert.deepEqual(readProjects(JSON.stringify([project])), [project]);
  assert.notEqual(storageKey("researcher-a"), storageKey("researcher-b"));
  assert.throws(() => readProjects('[{"mode":"new","id":"broken"}]'), /invalid_studio_storage/);
});

test("unusual reference headings and missing sections survive extraction without copying draft prose", () => {
  const project = createProject("similar");
  project.trace = extractTrace([
    { chunk_index: 0, page_number: 1, text: "A first unlabelled passage with no abstract." },
    { chunk_index: 1, page_number: 3, text: "Procedures for an experiment on a salt lake.", section: "Calibration under field conditions" },
    { chunk_index: 2, page_number: 4, text: "2. Results\nA reported observation was 34 cm." },
    { chunk_index: 3, page_number: 5, text: " " },
  ]);
  assert.deepEqual(project.trace.map(item => item.name), ["Unlabeled text", "Calibration under field conditions", "Results"]);
  assert.equal(project.trace[2].page, 4);
  assert.match(project.trace[2].evidence, /Actual observations/);
  assert.match(project.trace[2].passage, /34 cm/);
  project.followed = project.trace.map(item => item.id);
  const headings = createOutline(project);
  assert.deepEqual(headings.map(section => section.title), ["Calibration under field conditions", "Results", "Original contribution", "Limitations", "References"]);
  assert.ok(headings.every(section => section.body === ""));
});

test("manual positive claim assessments require an approved source, passage and locator", () => {
  const claim = { status: "Supported", sourceId: "p1", passage: "The river sample measured 34 cm.", locator: "4" };
  assert.equal(claimCanSave(claim, ["p2"]), false);
  assert.equal(claimCanSave({ ...claim, locator: "" }, ["p1"]), false);
  assert.equal(claimCanSave({ ...claim, passage: "" }, ["p1"]), false);
  assert.equal(claimCanSave(claim, ["p1"]), true);
  assert.equal(claimCanSave({ ...claim, status: "Not checked" }, []), true);
  assert.equal(cite({ id: "p1" }), " [@source-p1]");
  assert.equal(safeUrl("javascript:alert(1)"), "");
  assert.equal(safeUrl("https://user:secret@example.test"), "");
  assert.equal(safeUrl("https://example.test/paper"), "https://example.test/paper");
});

test("mock output requires review, stays tied to its section and cannot be inserted twice", () => {
  const project = { ...createProject("new"), sections: [{ id: "a", title: "Results", body: "Recorded observation." }] };
  const suggestion = mockSuggestion("Identify missing evidence", "a");
  project.suggestions = [suggestion];
  assert.equal(project.sections[0].body, "Recorded observation.");
  const edited = { ...suggestion, text: "Evidence needed for the comparison." };
  project.suggestions = [edited];
  assert.equal(reviewSuggestion({ ...project, sections: [] }, edited.id, "inserted"), null);
  const dismiss = reviewSuggestion(project, edited.id, "dismissed");
  assert.equal(dismiss.sections, undefined);
  const updated = { ...project, ...reviewSuggestion(project, edited.id, "inserted") };
  assert.equal(updated.sections[0].body, "Recorded observation.\n\nEvidence needed for the comparison.");
  assert.equal(reviewSuggestion(updated, edited.id, "inserted"), null);
});

test("restoring a draft version checkpoints intervening edits", () => {
  const before = { ...createProject("new"), title: "Early title", sections: [{ id: "a", title: "Methods", body: "Early text" }] };
  const version = snapshot(before);
  const after = { ...before, title: "New title", sections: [{ ...before.sections[0], body: "New text" }] };
  const restored = restore(after, version);
  assert.equal(restored.title, "Early title");
  assert.equal(restored.sections[0].body, "Early text");
  assert.equal(restored.versions[0].sections[0].body, "New text");
});

test("the outline adds an evidence-gaps section only after sources and a gap are recorded", () => {
  const project = createProject("new");
  assert.ok(!createOutline(project).some(section => section.title.includes("Evidence gaps")));
  project.approved = ["source"];
  project.gaps = [{ id: "gap", kind: "Observation", sourceId: "", description: "Check the sampling coverage." }];
  const sections = createOutline(project);
  assert.ok(sections.some(section => section.title === "Evidence gaps and research questions"));
  assert.ok(sections.every(section => !section.body));
});

test("replacement requires the selected text to remain at the expected position", () => {
  const project = { ...createProject("new"), sections: [{ id: "a", title: "Methods", body: "Old text stays." }] };
  const suggestion = { ...mockSuggestion("Improve writing", "a"), text: "New", selection: { start: 0, end: 3, text: "Old" } };
  project.suggestions = [suggestion];
  assert.equal(reviewSuggestion(project, suggestion.id, "inserted", true).sections[0].body, "New text stays.");
  const changed = { ...project, sections: [{ ...project.sections[0], body: "Other text stays." }] };
  assert.equal(reviewSuggestion(changed, suggestion.id, "inserted", true), null);
});

test("unsupported preview claims cannot be inserted unchanged", () => {
  const project = { ...createProject("new"), sections: [{ id: "s", title: "Results", body: "" }] };
  const suggestion = { ...mockSuggestion("Draft section", "s"), text: "The outcomes doubled.", preview: { claims: [
    { text: "The outcomes doubled.", status: "Unsupported" },
  ], evidence: [] } };
  project.suggestions = [suggestion];
  assert.equal(reviewSuggestion(project, suggestion.id, "inserted"), null);
  project.suggestions = [{ ...suggestion, text: "[Add verified outcome measurements.]" }];
  const result = reviewSuggestion(project, suggestion.id, "inserted");
  assert.equal(result.sections[0].body, "[Add verified outcome measurements.]");
});

test("accepted model preview keeps text clean, records source mappings and a rollback version", () => {
  const project = { ...createProject("new"), sections: [{ id: "s", title: "Literature review", body: "Prior draft." }] };
  const claim = "The field study followed cracks for 18 months.";
  project.approved = ["bridge-source"];
  project.candidates = [{ id: "bridge-source", title: "Field methods" }];
  project.suggestions = [{ ...mockSuggestion("Draft section", "s"), text: claim, preview: {
    project_version: 4, claims: [{ text: claim, passage_id: "bridge:1:hash", source_id: "bridge-source", status: "Supported" }],
    evidence: [{ id: "bridge:1:hash", source_id: "bridge-source", text: "Field measurements ran for 18 months.", page: 2 }],
  } }];
  const accepted = reviewSuggestion(project, project.suggestions[0].id, "inserted");
  // Citations live in the claim mapping, not in the manuscript text.
  assert.equal(accepted.sections[0].body, `Prior draft.\n\n${claim}`);
  assert.equal(accepted.claims[0].sourceId, "bridge-source");
  assert.equal(accepted.claims[0].locator, "2");
  assert.equal(accepted.claims[0].passageId, "bridge:1:hash");
  assert.equal(accepted.claims[0].contextVersion, 4);
  assert.equal(accepted.versions[0].sections[0].body, "Prior draft.");
  assert.equal(reviewSuggestion({ ...project, approved: [] }, project.suggestions[0].id, "inserted"), null);
});


test("Studio displays six stages while older account projects resume in the equivalent stage", () => {
  assert.deepEqual(studioStages, ["Understand", "Research", "Write", "Refine & Polish", "Originality Check", "Format", "Review & Export"]);
  assert.equal(stageOf({ ...createProject("new"), stage: "Format" }), "Format");
  assert.equal(stageOf(createProject("new")), "Understand");
  assert.equal(stageOf({ ...createProject("similar"), stage: undefined, step: 2 }), "Understand");
  assert.equal(stageOf({ ...createProject("new"), stage: undefined, step: 4 }), "Research");
  assert.equal(stageOf({ ...createProject("similar"), stage: undefined, editor: true }), "Write");
  assert.equal(stageOf({ ...createProject("new"), stage: "Review & Export" }), "Review & Export");
});

test("paper types retain their fallback outline", () => {
  for (const [topic, type, section] of [
    ["Systematic review of urban shade", "Review", "Comparative Analysis"],
    ["Experiment on classroom light", "Experimental", "Results"],
    ["Compare bridge inspection methods", "Comparative", "Comparison criteria"],
    ["A theory of regional development", "Theoretical", "Theoretical framework"],
    ["Validation protocol for air sensors", "Methodology", "Proposed method"],
  ]) {
    assert.equal(suggestedType(topic), type);
    const project = { ...createProject("new"), topic, paperType: type };
    assert.ok(suggestedOutline(project).includes(section));
  }
});

test("approved outline headings deduplicate without replacing authored sections", () => {
  const existing = { id: "author", title: "Evidence Synthesis", body: "Author notes" };
  const project = { ...createProject("similar"), objectives: "Review the original evidence.",
    sections: [existing], preparedOutline: ["", "evidence synthesis", "Evidence Synthesis", "Evidence limitations"] };
  const outline = createOutline(project);
  assert.equal(outline.length, 2);
  assert.equal(outline[0], existing);
  assert.equal(outline[1].title, "Evidence limitations");
  assert.equal(project.objectives, "Review the original evidence.");
  assert.deepEqual(project.gaps, []);
});

test("assistant routes natural questions to existing writing tasks", () => {
  assert.equal(assistantTaskFor("Can you explain this?", "Draft section"), "Explain selected text");
  assert.equal(assistantTaskFor("Check my citations", "Draft section"), "Check claims and citations");
  assert.equal(assistantTaskFor("Help me get started", "Draft section"), "Draft section");
});

test("Markdown includes approved cited sources once and preserves unresolved source markers", () => {
  const project = { ...createProject("new"), title: "Urban heat", approved: ["open"], candidates: [
    { id: "open", title: "Tree shade", authors: "Test Author", date: "2020", url: "https://example.org/study" },
    { id: "retired", title: "Retired Source", url: "https://example.org/other" },
  ], sections: [
    { id: "a", title: "Introduction", body: "An observation. [@source-open] A missing reference. [@source-retired]" },
    { id: "b", title: "Discussion", body: "Another observation. [@source-open]" },
  ] };
  const output = manuscriptMarkdown(project);
  assert.match(output, /An observation\. \[1\]/);
  assert.match(output, /Another observation\. \[1\]/);
  assert.match(output, /\[@source-retired\]/);
  assert.match(output, /\[1\] Tree shade · Test Author · 2020 <https:\/\/example.org\/study>/);
  assert.doesNotMatch(output, /Retired Source/);
});

test("legacy inline citation markers move into claim mappings and leave clean text", () => {
  const project = { ...createProject("new"), approved: ["s1"], candidates: [{ id: "s1", title: "Source" }],
    sections: [{ id: "a", title: "Introduction", body: "Shade lowers heat [@source-s1]. Trees help." }] };
  const patch = migrateInlineCitations(project);
  assert.equal(patch.sections[0].body, "Shade lowers heat. Trees help.");
  assert.deepEqual(patch.claims.map(claim => [claim.text, claim.sourceId, claim.status]), [["Shade lowers heat", "s1", "Not checked"]]);
  assert.equal(migrateInlineCitations({ ...project, sections: [{ id: "a", title: "I", body: "Clean." }] }), null);
});

test("section status reflects generation and verification state", () => {
  assert.equal(sectionStatus({ id: "a", title: "A", body: "" }).label, "Empty");
  assert.equal(sectionStatus({ id: "a", title: "A", body: "Text.", generated: { runId: "r", state: "pending_verification" } }).label, "Awaiting final review");
  assert.equal(sectionStatus({ id: "a", title: "A", body: "Text.", generated: { runId: "r", state: "verified" } }).tone, "verified");
  assert.deepEqual(sectionStatus({ id: "a", title: "Abstract", body: "This review examines X.", generated: { runId: "r", state: "insufficient_evidence" } }),
    { label: "Needs more evidence", tone: "warning" });
});

test("sources explain why their full text is not used as evidence", () => {
  assert.equal(fullTextNote({ fullTextStatus: "full_text_unavailable", fullTextReason: "access_refused" }),
    "Not used as evidence: the publisher refused automated access.");
  assert.equal(fullTextNote({ fullTextStatus: "evidence_indexed", fullTextReason: null }), "");
  assert.equal(fullTextNote({ fullTextStatus: "full_text_unavailable", fullTextReason: "new_code" }), "Not used as evidence: new code.");
});

test("markdown export carries accepted tables, the disclosure and a draft notice", () => {
  const project = { ...createProject("new"), title: "Paper", sections: [
    { id: "c", title: "Comparative Analysis", body: "Studies differ." }, { id: "d", title: "Discussion", body: "Meaning." }],
    verification: { status: "incomplete", runId: "r", counts: {}, removed: [], emptySections: [], failedBatches: 0 },
    tables: [{ id: "t", kind: "literature_comparison", title: "Comparison", caption: "Quoted.", columns: ["Study", "Findings"],
      rows: [["Ruiz (2024)", "A | B"]], accepted: true }, { id: "u", kind: "x", title: "Hidden", caption: "", columns: ["A", "B"], rows: [["1", "2"]] }] };
  const output = manuscriptMarkdown(project, "Drafted with AI assistance.");
  assert.match(output, /> DRAFT/);
  assert.ok(output.indexOf("| Study | Findings |") > output.indexOf("## Comparative Analysis"));
  assert.ok(output.indexOf("| Study | Findings |") < output.indexOf("## Discussion"));
  assert.match(output, /\| Ruiz \(2024\) \| A \\\| B \|/);
  assert.doesNotMatch(output, /Hidden/);
  assert.match(output, /## AI assistance disclosure\n\nDrafted with AI assistance\./);
});
