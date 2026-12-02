import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const source = new URL("../src/studio/sourceReadiness.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(source, "utf8"), source.pathname);
const { sourceReadiness, readinessSummary } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const project = {
  approved: ["a", "b", "c", "d", "e"],
  candidates: [
    { id: "a", title: "Link only", fullTextStatus: "full_text_unavailable" },
    { id: "b", title: "Retrieved", fullTextStatus: "full_text_retrieved" },
    { id: "c", title: "Indexed, checking", paperId: "pc", fullTextStatus: "evidence_indexed" },
    { id: "d", title: "Indexed, verified", paperId: "pd", fullTextStatus: "evidence_indexed" },
    { id: "e", title: "Indexed, unverified", paperId: "pe", fullTextStatus: "evidence_indexed" },
    { id: "x", title: "Discovered only" },
  ],
};
const papers = [
  { id: "pc", status: "ready", publication_identity: { status: "checking" } },
  { id: "pd", status: "ready", publication_identity: { status: "verified_published" } },
  { id: "pe", status: "ready", publication_identity: { status: "not_verified", reason: "No academic record matched enough evidence from this PDF." } },
];

test("each approved source moves through distinct, recorded states", () => {
  const rows = sourceReadiness(project, papers);
  assert.deepEqual(rows.map(row => [row.source.id, row.retrieved, row.indexed, row.identity, row.ready]), [
    ["a", false, false, "not_started", false],
    ["b", true, false, "not_started", false],
    ["c", true, true, "checking", false],
    ["d", true, true, "verified", true],
    ["e", true, true, "unverified", false],
  ]);
  assert.equal(rows[0].nextStep, "Replace with an accessible source");
  assert.equal(rows[4].identityReason, "No academic record matched enough evidence from this PDF.");
  assert.equal(rows[4].nextStep, "Re-check or replace");
});

test("summary separates discovered, approved, indexed, verified and ready", () => {
  const summary = readinessSummary(sourceReadiness(project, papers), project.candidates.length);
  assert.deepEqual({ ...summary, attention: summary.attention.map(row => row.source.id) },
    { discovered: 6, approved: 5, retrieved: 4, indexed: 3, verified: 1, checking: 1, ready: 1, attention: ["e"] });
});

test("an indexed source missing from the Library view is still being checked, so the view refreshes", () => {
  const rows = sourceReadiness({ approved: ["n"], candidates: [{ id: "n", title: "New", paperId: "pn", fullTextStatus: "evidence_indexed" }] }, []);
  assert.equal(rows[0].identity, "checking");
  assert.equal(readinessSummary(rows, 1).checking, 1);
});

test("prepared indexed sources without a verification record settle as unverified", () => {
  const rows = sourceReadiness(project, papers.filter(paper => paper.id !== "pc"), true);
  assert.equal(rows.find(row => row.source.id === "c").identity, "unverified");
  assert.equal(readinessSummary(rows, project.candidates.length).checking, 0);
  assert.equal(readinessSummary(rows, project.candidates.length).ready, 1);
});
