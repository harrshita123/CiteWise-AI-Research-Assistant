import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const url = new URL("../src/studio/reviewMatrix.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(url, "utf8"), url.pathname);
const { reviewCsv, reviewFor, withReviewNote } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("projects without review data start with empty evidence fields", () => {
  const first = reviewFor({});
  const second = reviewFor({});
  const changed = withReviewNote(first, "paper-1", "locator", "Page 5");
  assert.deepEqual(second.notes, {});
  assert.equal(changed.notes["paper-1"].locator, "Page 5");
  assert.equal(withReviewNote(changed, "paper-1", "unknown", "Invalid"), changed);
  assert.deepEqual(reviewFor({ literatureReview: changed }), changed);
});

test("exports supplied sources with custom notes and protects spreadsheet cells", () => {
  const source = { id: "paper-1", title: 'An "Example", paper', authors: "=2+2", date: "", url: "", provenance: "Library" };
  const review = { columns: [{ id: "size", label: "Sample size" }], notes: {
    "paper-1": { size: "First row\nSecond row" }, "unapproved": { size: "Private comparison" },
  } };
  const csv = reviewCsv([source], review);
  assert.match(csv, /"Sample size"\r\n/);
  assert.match(csv, /"An ""Example"", paper","'=2\+2"/);
  assert.match(csv, /"First row\nSecond row"/);
  assert.doesNotMatch(csv, /Private comparison/);
});
