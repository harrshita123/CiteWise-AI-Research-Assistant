import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const source = new URL("../src/studio/sectionConfidence.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(source, "utf8"), source.pathname);
const { sectionConfidence, manuscriptReadiness, crossSectionRepetition, coverageThresholds } =
  await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const claim = (id, sectionId, text, status, sourceId = "s1", extra = {}) =>
  ({ id, sectionId, text, status, sourceId, passageId: `p-${id}`, locator: "2", passage: "", ...extra });

function project(overrides = {}) {
  const body = "Cover crops lowered nitrate losses in two field trials. Yields fell by 4% in dry years. "
    + "Soil carbon rose slowly over five seasons. Weed pressure declined under rye.";
  return {
    sections: [
      { id: "d", title: "Discussion", body, generated: { runId: "r", state: "needs_review", role: "discussion",
        tally: { drafted: 8, rejected: 1, removed: 2, revised: 1 } } },
      { id: "k", title: "Keywords", body: "Cover crops; nitrate", generated: { runId: "r", state: "deterministic" } },
      { id: "c", title: "Comparative Analysis", body: "", generated: { runId: "r", state: "insufficient_evidence", missing: ["Two comparable sources"] } },
      { id: "r", title: "References", body: "[1] A. (2020). Title.", generated: { runId: "r", state: "references" } },
    ],
    claims: [
      claim("1", "d", "Cover crops lowered nitrate losses in two field trials.", "Supported"),
      claim("2", "d", "Yields fell by 4% in dry years.", "Supported", "s2"),
      claim("3", "d", "Soil carbon rose slowly over five seasons.", "Partially supported"),
      claim("4", "d", "Weed pressure declined under rye.", "Unsupported"),
    ],
    references: [{ sourceId: "s1", text: "A", verified: true }, { sourceId: "s2", text: "B", verified: false }],
    verification: { status: "complete", runId: "r", counts: {}, removed: [], emptySections: [], failedBatches: 0 },
    ...overrides,
  };
}

test("evidence coverage is fully supported over assessed claims, with every count traceable", () => {
  const data = project();
  const result = sectionConfidence(data, data.sections[0]);
  assert.equal(result.kind, "assessed");
  assert.equal(result.coverage, 50); // 2 supported of 4 assessed
  assert.deepEqual(result.counts, { total: 4, supported: 2, partial: 1, unsupported: 1, contradicted: 0, unchecked: 0,
    corrected: 1, removed: 2, rejected: 1, drafted: 8, changed: 0, unassessed: 0 });
  // Removed statements stay visible in the original generation rate: 2 of 8 drafted statements survived fully supported.
  assert.equal(result.generationSupportRate, 25);
  assert.deepEqual(result.sources, ["s1", "s2"]);
  assert.deepEqual(result.numeric, { total: 1, supported: 1 });
  assert.deepEqual(result.identity, { verified: 1, unverified: 1, unknown: 0 });
  assert.equal(result.tone, "weak");
  assert.equal(result.label, "50% evidence coverage");
  assert.equal(result.badge, "50%");
  assert.equal(result.needsAttention, true);
});

test("the same project always gives the same result (no model, no randomness)", () => {
  const data = project();
  assert.deepEqual(sectionConfidence(data, data.sections[0]), sectionConfidence(structuredClone(data), data.sections[0]));
});

test("unchecked claims read as verification pending, never as a percentage", () => {
  const data = project({ claims: project().claims.map(row => ({ ...row, status: "Not checked" })) });
  const result = sectionConfidence(data, data.sections[0]);
  assert.equal(result.kind, "pending");
  assert.equal(result.coverage, null);
  assert.equal(result.label, "Verification pending");
});

test("sections without factual claims are not applicable or not assessed", () => {
  const data = project();
  assert.equal(sectionConfidence(data, data.sections[1]).label, "From project records");
  assert.equal(sectionConfidence(data, data.sections[3]).label, "Built from cited sources");
  assert.equal(sectionConfidence(data, data.sections[2]).label, "Not written");
  const author = { id: "a", title: "Methods", body: "We will interview twelve farmers." };
  assert.equal(sectionConfidence({ ...data, sections: [...data.sections, author] }, author).label, "Not assessed");
});

test("an author edit invalidates only the statements it changed", () => {
  const data = project();
  const section = { ...data.sections[0], body: data.sections[0].body.replace("Yields fell by 4% in dry years.", "Yields fell in dry years.") };
  const result = sectionConfidence({ ...data, sections: [section, ...data.sections.slice(1)] }, section);
  assert.equal(result.counts.changed, 1);
  assert.equal(result.counts.total, 3);
  assert.equal(result.counts.supported, 1);
});

test("thresholds are labelled heuristics and high coverage reads as strong", () => {
  assert.deepEqual(coverageThresholds, { strong: 85, moderate: 60 });
  const data = project({ claims: project().claims.map(row => ({ ...row, status: "Supported" })) });
  const result = sectionConfidence(data, data.sections[0]);
  assert.equal(result.coverage, 100);
  assert.equal(result.tone, "strong");
  assert.equal(result.label, "100% evidence coverage");
});

test("a comparison drawn from one source needs attention even when its claims are supported", () => {
  const section = { id: "x", title: "Comparative Analysis", body: "Rye reduced nitrate loss in one trial over four years of sampling. "
    + "Rye reduced weeds in the same trial according to repeated surveys of plots across the farm and seasons.",
    generated: { runId: "r", state: "verified", role: "comparative" } };
  const data = { ...project(), sections: [section], claims: [
    claim("a", "x", "Rye reduced nitrate loss in one trial over four years of sampling.", "Supported"),
    claim("b", "x", "Rye reduced weeds in the same trial according to repeated surveys of plots across the farm and seasons.", "Supported")] };
  const result = sectionConfidence(data, section);
  assert.equal(result.relevance.status, "attention");
  assert.match(result.relevance.notes[0], /two sources/);
});

test("readiness keeps separate statuses and never calls a draft with problems final", () => {
  const readiness = manuscriptReadiness(project());
  assert.equal(readiness.sections.total, 4);
  assert.equal(readiness.sections.withText, 3);
  assert.deepEqual(readiness.sections.empty, ["Comparative Analysis"]);
  assert.equal(readiness.sections.deterministic, 2);
  assert.equal(readiness.generationComplete, false);
  assert.equal(readiness.verification.unresolved, 1);
  assert.equal(readiness.references.unverified, 1);
  assert.equal(readiness.authorReviewed, false);
  assert.equal(readiness.exportEligibility, "draft");
  assert.deepEqual(readiness.attention.map(row => row.sectionId), ["d", "c"]);
});

test("a fully verified, complete manuscript with verified references is eligible for final export", () => {
  const data = project({
    sections: project().sections.filter(row => row.id !== "c"),
    claims: project().claims.map(row => ({ ...row, status: "Supported" })),
    references: [{ sourceId: "s1", text: "A", verified: true }, { sourceId: "s2", text: "B", verified: true }],
  });
  assert.equal(manuscriptReadiness(data).exportEligibility, "final");
  assert.equal(manuscriptReadiness({ ...data, verification: { ...data.verification, status: "incomplete" } }).exportEligibility, "draft");
});

test("repeated statements across sections are found deterministically", () => {
  const sentence = "Cover crops lowered nitrate losses in two separate field trials in Iowa.";
  const data = { sections: [{ id: "a", title: "Introduction", body: sentence }, { id: "b", title: "Conclusion", body: sentence }], claims: [] };
  assert.deepEqual(crossSectionRepetition(data), [{ sectionId: "b", otherSectionId: "a", text: sentence }]);
});

test("sentences the author adds are counted as not assessed, so the section cannot read as fully checked", () => {
  const data = project({ claims: project().claims.map(row => ({ ...row, status: "Supported" })) });
  const section = { ...data.sections[0], body: data.sections[0].body + " Hybrid schedules also cut commuting emissions sharply." };
  const updated = { ...data, sections: [section, ...data.sections.slice(1)] };
  const result = sectionConfidence(updated, section);
  assert.equal(result.counts.unassessed, 1);
  assert.equal(result.coverage, 100);
  assert.equal(result.tone, "moderate");
  assert.equal(result.label, "100% · partially assessed");
  assert.equal(result.partiallyAssessed, true);
  assert.equal(result.needsAttention, true);
  assert.equal(manuscriptReadiness(updated).verification.complete, false);
});

test("purpose review issues count only while their excerpt remains in the section", () => {
  const data = project();
  const review = { runId: "r", sections: ["d"], issues: [{ sectionId: "d", kind: "unsupported_causality",
    excerpt: "Soil carbon rose slowly over five seasons.", suggestion: "Say the sources report an association." }] };
  const flagged = sectionConfidence({ ...data, review }, data.sections[0]);
  assert.equal(flagged.relevance.status, "attention");
  assert.match(flagged.relevance.notes.join(" "), /States a cause the evidence does not/);
  const edited = { ...data.sections[0], body: data.sections[0].body.replace("Soil carbon rose slowly over five seasons.", "") };
  assert.doesNotMatch(sectionConfidence({ ...data, review, sections: [edited] }, edited).relevance.notes.join(" "), /States a cause/);
});

test("zero claims never shows a percentage, and written text is never 'not written'", () => {
  const abstract = { id: "a", title: "Abstract", body: "This review examines published evidence on cover crops.",
    generated: { runId: "r", state: "insufficient_evidence", role: "abstract", tally: { drafted: 3, rejected: 0, removed: 3, revised: 0 } } };
  const data = { ...project(), sections: [abstract], claims: [
    { id: "f", sectionId: "a", text: "This review examines published evidence on cover crops.", status: "Framing", sourceId: "", passageId: null, locator: "", passage: "" }] };
  const result = sectionConfidence(data, abstract);
  assert.equal(result.coverage, null);
  assert.equal(result.badge, "Needs evidence");
  assert.equal(result.label, "Written — needs stronger evidence");
  assert.equal(result.complete, true);
  assert.equal(result.counts.removed, 3);
  assert.equal(result.generationSupportRate, 0); // all three drafted statements were removed: 0 of 3 survive
});

test("removing unsupported statements cannot hide the original failure rate", () => {
  const data = project({ claims: project().claims.filter(row => row.status === "Supported") });
  const result = sectionConfidence(data, data.sections[0]);
  assert.equal(result.coverage, 100); // what remains is fully supported …
  assert.equal(result.counts.removed, 2);
  assert.equal(result.generationSupportRate, 25); // … but only 2 of 8 drafted statements survived
});

test("conflicting statements count as assessed but not supported", () => {
  const data = project({ claims: project().claims.map((row, index) => index === 3 ? { ...row, status: "Conflicting" } : row) });
  const result = sectionConfidence(data, data.sections[0]);
  assert.equal(result.counts.contradicted, 1);
  assert.equal(result.coverage, 50);
});

test("legacy drafts without generation counts say so instead of inventing them", () => {
  const legacy = { ...project().sections[0], generated: { runId: "r", state: "verified" } };
  const result = sectionConfidence({ ...project(), sections: [legacy] }, legacy);
  assert.equal(result.legacy, true);
  assert.equal(result.generationSupportRate, null);
});

test("some statements unchecked: percentage covers only assessed statements", () => {
  const data = project({ claims: project().claims.map((row, index) => index === 0 ? { ...row, status: "Not checked" } : row) });
  const result = sectionConfidence(data, data.sections[0]);
  assert.equal(result.coverage, 33); // 1 supported of 3 assessed
  assert.equal(result.partiallyAssessed, true);
  assert.equal(result.label, "33% · partially assessed");
});

test("older drafts with internal evidence labels are flagged for repair, never rewritten silently", () => {
  const data = project();
  const leaked = { id: "c", title: "Conclusion", body: "Parks cool cities, as supported by p6, p7, p8.", generated: { runId: "r", state: "verified" } };
  const readiness = manuscriptReadiness({ ...data, sections: [leaked] });
  assert.match(readiness.attention[0].reasons.join(" "), /internal evidence labels/);
  assert.equal(leaked.body, "Parks cool cities, as supported by p6, p7, p8.");
  const clean = { ...leaked, body: "The p53 gene was mutated in 40% of tumours." };
  assert.doesNotMatch(manuscriptReadiness({ ...data, sections: [clean] }).attention.map(row => row.reasons.join(" ")).join(" "), /internal evidence labels/);
});

test("a section is purpose-checked only when a review actually covered it", () => {
  const base = project();
  const section = { ...base.sections[0], body: base.sections[0].body + " Residue cover also reduced surface runoff during autumn storms on sloping plots across both sites." };
  const data = { ...base, sections: [section, ...base.sections.slice(1)] };
  // No review has run: the section is not reported as checked, even though it has a known role.
  assert.equal(sectionConfidence(data, section).relevance.status, "unknown");
  const complete = { runId: "r", status: "complete", sections: ["d"], issues: [] };
  assert.equal(sectionConfidence({ ...data, review: complete }, section).relevance.status, "ok");
  // A failed or truncated review never reads as "no problems found".
  const failed = { runId: "r", status: "failed", sections: [], failedSections: ["d"], issues: [] };
  const result = sectionConfidence({ ...data, review: failed }, section);
  assert.equal(result.relevance.status, "unknown");
  assert.equal(result.relevance.failed, true);
  const partial = { runId: "r", status: "partial", sections: ["x"], failedSections: ["d"], issues: [] };
  assert.equal(sectionConfidence({ ...data, review: partial }, section).relevance.status, "unknown");
});
