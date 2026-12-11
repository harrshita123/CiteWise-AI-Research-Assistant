import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/utils/evidenceOutcome.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const { answerStateLabel } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("an answer that only quotes the passages for part of a question is not called insufficient", () => {
  assert.equal(answerStateLabel("INSUFFICIENT_EVIDENCE", "partially_supported"), "Partly answered · quoted passages only");
  assert.equal(answerStateLabel("INSUFFICIENT_EVIDENCE", "insufficient_evidence"), "Insufficient evidence");
  assert.equal(answerStateLabel("INSUFFICIENT_EVIDENCE", "not_mentioned"), "Insufficient evidence");
  assert.equal(answerStateLabel("VERIFIED", "answered"), null);
});
