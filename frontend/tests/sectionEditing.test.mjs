import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

async function load(name) {
  const file = new URL(`../src/studio/${name}.ts`, import.meta.url);
  const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
  return import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
}
const { applySectionEdit, citationChanges, matchExplanation, needsReview, paragraphRange, restorePreviousSection, reviewOrder,
  sentenceRange, wordDiff } = await load("sectionEditing");

const body = "Walking raises step counts. Trials ran for three years.\nThe effect held at follow-up.";
const project = () => ({
  updated: "2026-01-01T00:00:00.000Z",
  sections: [{ id: "s1", title: "Results", body, generated: { runId: "r", state: "verified" } }, { id: "s2", title: "Other", body: "Kept." }],
  claims: [
    { id: "c1", sectionId: "s1", text: "Walking raises step counts.", status: "Verified" },
    { id: "c2", sectionId: "s1", text: "Trials ran for three years.", status: "Verified" },
    { id: "c3", sectionId: "s2", text: "Kept.", status: "Verified" },
  ],
});

test("the word diff marks only what changed and reproduces both versions", () => {
  const parts = wordDiff("Trials ran for three years.", "Trials ran for five years.");
  assert.deepEqual(parts.filter(part => part.kind !== "same").map(part => [part.kind, part.text]), [["removed", "three"], ["added", "five"]]);
  assert.equal(parts.filter(part => part.kind !== "added").map(part => part.text).join(""), "Trials ran for three years.");
  assert.equal(parts.filter(part => part.kind !== "removed").map(part => part.text).join(""), "Trials ran for five years.");
});

test("sentence and paragraph ranges contain the issue", () => {
  const start = body.indexOf("three");
  const [from, to] = sentenceRange(body, start, start + 5);
  assert.equal(body.slice(from, to), "Trials ran for three years.");
  const [p0, p1] = paragraphRange(body, body.indexOf("effect"));
  assert.equal(body.slice(p0, p1), "The effect held at follow-up.");
});

test("an edit keeps the previous text and unchecks only statements whose wording changed", () => {
  const edited = applySectionEdit(project(), "s1", body.replace("three", "five"));
  // A newer change time makes the save write the edit instead of reusing the stored version.
  assert.ok(Date.parse(edited.updated) > Date.parse(project().updated));
  assert.deepEqual(edited.claims.map(claim => claim.status), ["Verified", "Not checked", "Verified"]);
  assert.equal(edited.sections[0].generated.state, "pending_verification");
  assert.equal(edited.sections[1].body, "Kept.");
  assert.equal(edited.sectionHistory.s1.at(-1).body, body);
  assert.deepEqual(citationChanges(project().claims.slice(0, 2), edited.claims.slice(0, 2), edited.sections[0].body), { removed: 1, unchecked: 1 });

  const restored = restorePreviousSection(edited, "s1");
  assert.ok(Date.parse(restored.updated) > Date.parse(edited.updated));
  assert.equal(restored.sections[0].body, body);
  assert.equal(restored.sections[0].generated.state, "verified");
  assert.deepEqual(restored.claims.filter(claim => claim.sectionId === "s1").map(claim => claim.status), ["Verified", "Verified"]);
  assert.equal(restored.sectionHistory.s1.length, 0);
});

test("an unchanged save changes nothing, and restoring without history is a no-op", () => {
  const original = project();
  assert.equal(applySectionEdit(original, "s1", body), original);
  assert.equal(restorePreviousSection(original, "s1"), original);
});

test("sections needing review come first, most severe first", () => {
  const row = (section_id, status, high_severity = 0, blocking_matches = 0) => ({ section_id, status, high_severity, blocking_matches, scientific_issues: 0 });
  const rows = [row("a", "eligible"), row("b", "author_review_required"), row("c", "needs_originality_review", 1),
    row("d", "needs_scientific_review"), row("e", "needs_originality_review", 3), row("f", "not_checked")];
  assert.deepEqual(reviewOrder(rows).map(item => item.section_id), ["e", "c", "d", "b", "a", "f"]);
  const tied = [row("x", "needs_originality_review", 2, 3), row("y", "needs_originality_review", 2, 9)];
  assert.deepEqual(reviewOrder(tied).map(item => item.section_id), ["y", "x"]);
  assert.deepEqual(rows.filter(needsReview).map(item => item.section_id), ["b", "c", "d", "e"]);
});

test("every match explanation is a plain instruction, not an internal code", () => {
  for (const category of ["exact_overlap", "cited_excessive_copy", "near_duplicate", "missing_attribution", "close_paraphrase", "repeated_content"]) {
    const text = matchExplanation({ category, category_label: "", action: "" });
    assert.doesNotMatch(text, /_/);
    assert.match(text, /^[A-Z].*\.$/);
  }
  assert.equal(matchExplanation({ category: "unknown_kind", category_label: "Label", action: "" }), "Label");
});
