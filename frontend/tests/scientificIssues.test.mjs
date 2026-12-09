import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const source = new URL("../src/studio/scientificIssues.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(source, "utf8"), source.pathname);
const { openScientificIssues, attributionChanges, ruleText, auditLabel } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const claim = { id: "c1", text: "Prefix-Tuning achieves 98-99% with fewer than 5% of parameters.", hash: "h1", sectionId: "s1" };
const issue = { id: "i1", claimId: "c1", claimHash: "h1", sectionId: "s1", text: claim.text, rules: ["missing_method_or_named_term"],
  reviewPassages: [], status: "open" };
const project = (overrides = {}) => ({ claims: [claim], sections: [{ id: "s1", title: "Results", body: `Intro. ${claim.text}` }],
  scientificReview: { issues: [issue] }, ...overrides });

test("an issue stays open only while its claim is unchanged in the manuscript", () => {
  assert.equal(openScientificIssues(project()).length, 1);
  assert.equal(openScientificIssues(project({ scientificReview: { issues: [{ ...issue, status: "corrected" }] } })).length, 0);
  assert.equal(openScientificIssues(project({ claims: [{ ...claim, hash: "h2" }] })).length, 0);
  assert.equal(openScientificIssues(project({ sections: [{ id: "s1", title: "Results", body: "Rewritten by the author." }] })).length, 0);
  // Similarity state is irrelevant: only the scientific issue record and the claim decide.
  assert.equal(openScientificIssues(project({ originality: { status: "no_unresolved_issues" } })).length, 1);
});

test("attribution changes are listed separately and only when they differ", () => {
  const proposal = { attribution: {
    before: { source: "Survey", locator: "9", methods: ["Prefix-Tuning"], numbers: ["5%", "98-99%"] },
    after: { source: "Survey", locator: "15", methods: ["LoRA", "QLoRA"], numbers: ["5%", "98-99%"] } } };
  assert.deepEqual(attributionChanges(proposal).map(row => row.label), ["Methods named", "Source location"]);
  assert.equal(ruleText("missing_method_or_named_term"), "the cited passage does not name the method or term the claim names");
});

test("audit labels never present an author's acknowledgement or an evidence-rule check as independent verification", () => {
  const kept = auditLabel({ status: "author_confirmed" });
  assert.match(kept, /author acknowledgement/);
  assert.match(kept, /not independent verification/);
  const edited = auditLabel({ status: "applied", method: "author_edit" });
  assert.match(edited, /evidence rules passed/);
  assert.match(edited, /not an independent scientific review/);
  assert.match(auditLabel({ status: "applied", method: "model_proposal" }), /after author approval/);
  assert.match(auditLabel({ status: "evidence_check_failed" }), /not applied/);
});

test("issue explanations are complete plain sentences", async () => {
  const { issueExplanation } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
  assert.equal(issueExplanation("missing_method_or_named_term"),
    "The method in your manuscript does not match the method described in the cited source.");
  assert.match(issueExplanation("some_new_rule"), /^This statement needs checking: .*\.$/);
});
