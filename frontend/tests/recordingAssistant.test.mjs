import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

function moduleUrl(code) { return `data:text/javascript;base64,${Buffer.from(code).toString("base64")}`; }

async function compiled(path) {
  const url = new URL(path, import.meta.url);
  const { code } = await transformWithOxc(await readFile(url, "utf8"), url.pathname);
  return code;
}
const sourceModule = moduleUrl(await compiled("../src/studio/recordingSources.ts"));
const { manuscriptSources, missingManuscriptSources, matchManuscriptSources } = await import(sourceModule);
const assistantCode = await compiled("../src/demo/studioAssistant.ts");
const { assistantArtifact, recordingQuestions, reviewExercise } = await import(moduleUrl(
  assistantCode.replace("../studio/recordingSources", sourceModule)));
const { sectionConfidence, manuscriptReadiness } = await import(moduleUrl(await compiled("../src/studio/sectionConfidence.ts")));
const readProject = async name => JSON.parse(await readFile(new URL(`../public/demo/${name}-project-v3.json`, import.meta.url)));

test("prepared edits preserve saved factual support and source questions are explicitly scoped", async () => {
  for (const kind of ["rag", "social"]) {
    const project = await readProject(kind);
    assert.equal(manuscriptReadiness(project).exportEligibility, "final");
    const intro = project.sections.find(row => row.title === "Introduction");
    for (const section of project.sections.filter(row => row.generated.state === "verified")) {
      for (const action of ["improve", "expand", "rewrite"]) {
        const artifact = assistantArtifact(kind, project, project, section, action, "", "");
        assert.equal(artifact.data.kind, "draft");
        assert.notEqual(artifact.data.text, section.body);
        assert.doesNotMatch(artifact.data.text, /\u2014/u);
        for (const claim of project.claims.filter(row => row.sectionId === section.id && row.status === "Supported"))
          assert.ok(artifact.data.text.includes(claim.text));
        for (const claim of artifact.data.recording_claims.filter(row => row.status === "Supported"))
          assert.ok(project.approved.includes(claim.sourceId) && project.claims.some(row => row.passage === claim.passage && row.text === claim.text));
      }
    }
    for (const question of recordingQuestions) {
      const artifact = assistantArtifact(kind, project, project, intro, "question", question, "");
      assert.ok(new Set(artifact.data.evidence.map(row => row.source_id)).size >= 2);
      assert.doesNotMatch(artifact.data.text, /\u2014/u);
    }
    assert.match(assistantArtifact(kind, project, project, intro, "question", "What is Venus's temperature?", ""), /outside the prepared demo/);
    assert.match(assistantArtifact(kind, project, { ...project, approved: [] }, intro, "compare", "", ""), /Approve the prepared sources/);
  }
});

test("the review exercise retains real draft eligibility and the checked and unchecked counts", async () => {
  const source = await readProject("social");
  const project = reviewExercise(source);
  const section = project.sections.find(row => row.title === "Comparative Analysis");
  const result = sectionConfidence(project, section);
  assert.equal(result.coverage, 40);
  for (const [key, value] of Object.entries({ supported: 2, unchecked: 1, unsupported: 1, contradicted: 1, partial: 1 }))
    assert.equal(result.counts[key], value);
  assert.equal(manuscriptReadiness(project).exportEligibility, "draft");
  assert.equal(manuscriptReadiness(source).exportEligibility, "final");
});

test("replay accepts approved indexed attachment aliases and ignores an uncited catalogue record", async () => {
  const fixture = await readProject("rag");
  const required = manuscriptSources(fixture);
  assert.equal(required.length, 4);
  const [first] = required;
  const approved = required.map((source, index) => index ? source : { ...source, id: "saved-library-record" });
  const project = { ...fixture, candidates: approved, approved: approved.map(source => source.id) };
  assert.equal(missingManuscriptSources(required, project).length, 0);
  assert.equal(matchManuscriptSources(required, project).get(first.id), "saved-library-record");
  for (const attachment of [{ paperId: "different-paper" }, { fullTextStatus: "full_text_unavailable" }]) {
    assert.deepEqual(missingManuscriptSources(required, { ...project, candidates: [{ ...approved[0], ...attachment }, ...approved.slice(1)] }), [first]);
  }
  assert.deepEqual(missingManuscriptSources(required, { ...project, approved: project.approved.slice(1) }), [first]);
});
