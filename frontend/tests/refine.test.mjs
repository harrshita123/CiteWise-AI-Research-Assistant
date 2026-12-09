import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/studio/refine.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const refine = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const BODY = "Smith et al. (2020) found a gain (Fig. 2). It was small.\n\nA second paragraph follows. It ends here.";

test("modes and strengths match the server's settings", async () => {
  const server = await readFile(new URL("../../backend/app/routers/orchestra.py", import.meta.url), "utf8");
  const block = server.slice(server.indexOf("class RefineRequest"), server.indexOf("class StartRun"));
  for (const row of [...refine.REFINE_MODES, ...refine.STRENGTHS]) assert.ok(block.includes(`"${row.id}"`), row.id);
  assert.equal(refine.REFINE_MODES.length, 10);
  assert.equal(refine.STRENGTHS.length, 5);
});

test("sentences skip abbreviations and scopes widen to whole units", () => {
  const rows = refine.sentences(BODY).map(([from, to]) => BODY.slice(from, to));
  assert.deepEqual(rows, ["Smith et al. (2020) found a gain (Fig. 2).", "It was small.", "A second paragraph follows.", "It ends here."]);
  const [from, to] = refine.scopeRange(BODY, "sentence", 10, 12);
  assert.equal(BODY.slice(from, to), rows[0]);
  const [pFrom, pTo] = refine.scopeRange(BODY, "paragraph", 50);
  assert.equal(BODY.slice(pFrom, pTo), "Smith et al. (2020) found a gain (Fig. 2). It was small.");
  assert.equal(refine.paragraphs(BODY).length, 2);
});

test("statistics count the text and the readability formula is labelled as an estimate", () => {
  const stats = refine.textStats("Walking improves health. Walking improves mood. Walking improves sleep and walking helps.");
  assert.equal(stats.words, 12);
  assert.equal(stats.sentences, 3);
  assert.equal(stats.paragraphs, 1);
  assert.equal(stats.averageSentence, 4);
  assert.deepEqual(stats.repeated, [{ word: "walking", count: 4 }, { word: "improves", count: 3 }]);
  assert.equal(typeof stats.readingEase, "number");
  assert.equal(refine.textStats("Too short.").readingEase, null);
  assert.match(refine.readingLabel(null), /short/);
});

test("diff summary separates added, removed, modified and kept words", () => {
  const parts = [{ kind: "same", text: "The trial " }, { kind: "removed", text: "showed" }, { kind: "added", text: "demonstrated" },
    { kind: "same", text: " gains" }, { kind: "added", text: " overall" }, { kind: "removed", text: " today" }];
  assert.deepEqual(refine.diffSummary(parts), { added: 1, removed: 1, modified: 1, kept: 3 });
});

test("accepting some changes keeps the others and the text between them", () => {
  const body = "One. Two. Three.";
  const segments = [{ id: "s1", start: 0, end: 4, before: "One.", after: "First.", changed: true, claim_ids: [] },
    { id: "s2", start: 5, end: 9, before: "Two.", after: "Second.", changed: true, claim_ids: [] }];
  assert.equal(refine.composeSegments(body, 0, body.length, segments, new Set(["s2"])), "One. Second. Three.");
  assert.equal(refine.composeSegments(body, 0, 9, segments, new Set(["s1", "s2"])), "First. Second.");
});

test("accepted grammar suggestions are applied in order without overlaps", () => {
  const body = "The the model saw a error.";
  const rows = [{ start: 0, end: 8, original: "The the ", replacement: "The ", category: "repetition", severity: "error", explanation: "", origin: "rule" },
    { start: 4, end: 8, original: "the ", replacement: "", category: "x", severity: "error", explanation: "", origin: "rule" },
    { start: 18, end: 19, original: "a", replacement: "an", category: "grammar", severity: "error", explanation: "", origin: "rule" }];
  assert.equal(refine.applySuggestions(body, 0, body.length, rows), "The model saw an error.");
});

test("protected items are located without overlaps", () => {
  const ranges = refine.protectedRanges("GPT-4 beat GPT-4o by 2%.", [{ text: "GPT-4", kind: "name", reason: "" },
    { text: "GPT-4o", kind: "name", reason: "" }, { text: "2%", kind: "number", reason: "" }]);
  assert.deepEqual(ranges.map(row => row.item.text), ["GPT-4", "GPT-4o", "2%"]);
});

test("local synonyms keep capitalisation and only whole words qualify", () => {
  assert.deepEqual(refine.localSynonyms("Shows").slice(0, 2), ["Demonstrates", "Indicates"]);
  assert.deepEqual(refine.localSynonyms("ResNet"), []);
  assert.deepEqual(refine.wordAt("We used data.", 4, 5), { start: 3, end: 7, word: "used" });
  assert.equal(refine.wordAt("We used 50 samples.", 8, 10), null);
});

test("a proposal is rebuilt from its own original text, not from text saved later", () => {
  const result = { start: 10, end: 24, original: "One. Two.  X", segments: [
    { id: "s1", start: 10, end: 14, before: "One.", after: "First.", changed: true, claim_ids: [] },
    { id: "s2", start: 15, end: 19, before: "Two.", after: "Second.", changed: true, claim_ids: [] }] };
  result.original = "One. Two.";
  result.end = 19;
  assert.equal(refine.proposalText(result, new Set(["s1", "s2"])), "First. Second.");
  assert.equal(refine.proposalText(result, new Set(["s2"])), "One. Second.");
});
