import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/studio/refine.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const refine = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
async function importTs(path) {
  const url = new URL(path, import.meta.url);
  const { code: source } = await transformWithOxc(await readFile(url, "utf8"), url.pathname);
  return import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
}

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

test("removed and added words are separated so they never read as one word", () => {
  const parts = refine.readableDiff([{ kind: "same", text: "a " }, { kind: "removed", text: "big" }, { kind: "added", text: "substantial" },
    { kind: "same", text: " effect" }]);
  assert.equal(parts[1].gap, true);
  assert.equal(parts[2].gap, undefined);
  assert.equal(parts.map(part => part.text).join(""), "a bigsubstantial effect");
});

test("a rewritten phrase reads as one removed phrase and one added phrase", async () => {
  const { wordDiff } = await importTs("../src/studio/sectionEditing.ts");
  const parts = refine.readableDiff(wordDiff("and a lot of adults do not reach recommended levels.",
    "and many adults are not active enough to meet recommended levels."));
  const changed = parts.filter(part => part.kind !== "same");
  assert.deepEqual(changed.map(part => [part.kind, part.text]), [
    ["removed", "a lot of adults do not reach"], ["added", "many adults are not active enough to meet"]]);
  assert.equal(changed[0].gap, true);
  assert.equal(parts.filter(part => part.kind !== "removed").map(part => part.text).join(""),
    "and many adults are not active enough to meet recommended levels.");
});

test("history pairs show each change's before and after text from the section snapshots", () => {
  const entries = [{ runId: "r1", created: "1" }, { runId: "r2", created: "2" }, { runId: "gone", created: "3" }];
  const snapshots = [{ runId: "r1", body: "first" }, { runId: "r2", body: "second" }];
  assert.deepEqual(refine.historyPairs(entries, snapshots, "third"), [
    { before: "first", after: "second" }, { before: "second", after: "third" }, { before: null, after: null }]);
});

test("refused suggestions come with a next step that fits the reason", () => {
  assert.match(refine.failureAdvice("uncertainty_removed"), /lower strength/);
  assert.match(refine.failureAdvice("protected_changed"), /locked values/);
  assert.match(refine.failureAdvice("writing_error_introduced"), /not grammatical/);
  assert.match(refine.failureAdvice("claim_not_supported"), /source passage/);
  assert.ok(refine.failureAdvice("anything_else").length > 0);
  assert.deepEqual(refine.PRIMARY_MODES, ["standard", "academic", "formal", "fluency", "simplify", "shorten", "natural"]);
  assert.ok(!refine.PRIMARY_MODES.includes("grammar"));  // Grammar is its own tool, not a writing style
  assert.ok(refine.BETA_MODES.every(id => !refine.PRIMARY_MODES.includes(id)));
  assert.ok(refine.PRIMARY_MODES.every(id => refine.REFINE_MODES.some(row => row.id === id)));
});

test("the scope follows the selection: nothing selected is the section, a selection widens to whole sentences", () => {
  const text = "First sentence here. Second one follows.\n\nA new paragraph starts. It ends here.";
  assert.deepEqual(refine.autoScope(text, null), { start: 0, end: text.length, kind: "section", words: 13 });
  const word = refine.autoScope(text, { start: 2, end: 6 });
  assert.equal(text.slice(word.start, word.end), "First sentence here.");
  assert.equal(word.kind, "sentence");
  const across = refine.autoScope(text, { start: 10, end: 25 });
  assert.equal(text.slice(across.start, across.end), "First sentence here. Second one follows.");
  assert.equal(across.kind, "paragraph");
  const passage = refine.autoScope(text, { start: 25, end: 50 });
  assert.equal(passage.kind, "passage");
  assert.equal(refine.autoScope(text, { start: 0, end: text.length }).kind, "section");
  assert.equal(refine.autoScope(text, { start: 3, end: 3 }).kind, "section");
  assert.equal(refine.scopeLabel("Improving", "Abstract", refine.autoScope(text, null)), "Improving Abstract — 13 words");
  assert.equal(refine.scopeLabel("Checking", "Abstract", word), "Checking selected sentence — 3 words");
});

test("a proposal belongs to one request: another style, range, section or text is a different request", () => {
  const text = "Models differ in cost. They also differ in accuracy.";
  const all = refine.autoScope(text, null);
  const base = refine.requestKey("s1", text, all, "paraphrase", "academic");
  assert.equal(base, refine.requestKey("s1", text, all, "paraphrase", "academic"));
  assert.notEqual(base, refine.requestKey("s1", text, all, "paraphrase", "standard"));
  assert.notEqual(base, refine.requestKey("s2", text, all, "paraphrase", "academic"));
  assert.notEqual(base, refine.requestKey("s1", text, refine.autoScope(text, { start: 0, end: 5 }), "paraphrase", "academic"));
  assert.notEqual(base, refine.requestKey("s1", text.replace("cost", "price"), all, "paraphrase", "academic"));
});

test("results are described honestly: a spelling fix is minor, never a rewrite", () => {
  const segment = (changed) => ({ id: "s1", start: 0, end: 5, before: "a", after: "b", changed, claim_ids: [] });
  const make = (extra) => ({ status: "proposed", segments: [segment(true)], change: { level: "rewrite" }, ...extra });
  assert.equal(refine.outcomeOf(make({})), "rewrite");
  assert.equal(refine.outcomeOf(make({ change: { level: "minor" } })), "minor");
  assert.equal(refine.outcomeOf(make({ partial: true })), "partial");
  assert.equal(refine.outcomeOf(make({ segments: [segment(false)] })), "unchanged");
  assert.equal(refine.outcomeOf(make({ status: "failed" })), "refused");
  assert.match(refine.OUTCOME_TEXT.minor, /No substantial rewrite/);
  assert.match(refine.OUTCOME_TEXT.refused, /original text is unchanged/);
  assert.match(refine.plainReason("protected_content_moved"), /research value, name or citation/);
});

test("a reopened project restores a pending proposal only for the text it was made for", () => {
  const body = "First sentence here. Second sentence here.";
  const run = { id: "r1", task: "refine_text", status: "awaiting_review", artifacts: [{ role: "polish", data: {
    operation: "rewrite", mode: "academic", section_id: "s1", start: 0, end: body.length, original: body } }] };
  const restored = refine.restoredRequest(run, [{ id: "s1", body }]);
  assert.equal(restored.runId, "r1");
  assert.equal(restored.tool, "paraphrase");
  assert.equal(restored.key, refine.requestKey("s1", body, { start: 0, end: body.length, kind: "section", words: 0 }, "paraphrase", "academic"));
  assert.equal(refine.restoredRequest(run, [{ id: "s1", body: body + " Edited." }]).runId, "r1");  // the range itself is unchanged
  assert.equal(refine.restoredRequest(run, [{ id: "s1", body: "Changed text entirely." }]), null);
  assert.equal(refine.restoredRequest({ ...run, status: "accepted" }, [{ id: "s1", body }]), null);
  assert.equal(refine.restoredRequest({ ...run, task: "manuscript" }, [{ id: "s1", body }]), null);
});
