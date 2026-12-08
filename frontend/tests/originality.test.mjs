import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/studio/originality.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const { authorProblems, emptyAuthor, headline, highlightSegments, openMatches, originalityStageLabel, similarityText } =
  await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const match = (start, end, extra = {}) => ({ id: `${start}-${end}`, start, end, review: "open", permitted: false, ...extra });

test("highlights follow the report's offsets and merge overlapping matches", () => {
  const body = "Alpha beta gamma delta epsilon.";
  const segments = highlightSegments(body, [match(6, 16), match(11, 22), match(40, 50)]);
  assert.deepEqual(segments.map(row => [row.text, Boolean(row.match)]),
    [["Alpha ", false], ["beta gamma", true], [" delta", true], [" epsilon.", false]]);
  assert.equal(segments.map(row => row.text).join(""), body);
});

test("the headline never turns missing coverage into 0%", () => {
  assert.equal(headline(undefined).value, "Not checked");
  assert.equal(headline({ status: "insufficient_source_coverage", status_label: "" }).value, "Insufficient source coverage");
  const report = { status: "revision_required", status_label: "", metrics: { adjusted_similarity: 58.6, matched_words_adjusted: 17, eligible_words: 29 } };
  assert.deepEqual(headline(report), { value: "58.6%", detail: "58.6% (17 of 29 words)" });
  assert.equal(similarityText(0, 0, null), "No eligible text");
});

test("open issues exclude permitted and reviewed matches", () => {
  const report = { matches: [match(0, 1), match(2, 3, { permitted: true }), match(4, 5, { review: "dismissed" })] };
  assert.deepEqual(openMatches(report).map(row => row.id), ["0-1"]);
});

test("progress labels come from the run's real stage", () => {
  assert.equal(originalityStageLabel("originality_check", 0), "Checking manuscript originality");
  assert.equal(originalityStageLabel("originality_check", 2), "Rechecking revised manuscript (revision 2)");
  assert.equal(originalityStageLabel("originality_literature", 1), "Returning to literature review");
  assert.equal(originalityStageLabel("section", 1, "originality"), "Regenerating affected sections");
  assert.equal(originalityStageLabel("section", null, null), "");
});

test("author details are validated but never filled in", () => {
  assert.deepEqual(authorProblems({ ...emptyAuthor(), name: "A" }), []);
  assert.equal(authorProblems({ ...emptyAuthor(), email: "x", orcid: "1234" }).length, 2);
  assert.equal(emptyAuthor().name, "");
});
