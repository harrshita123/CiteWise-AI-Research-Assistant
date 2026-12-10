import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/services/passageText.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const { wholeSentences } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

// From arXiv 2407.19825 (Concise Thoughts), as indexed: the chunk starts inside a citation and stops mid-sentence.
const chunk = "al., 2024a)). Starting from Equation (2), the conciseness of an output can be integrated with its correctness "
  + "by multiplying the indicator function by a penalty term. This yields the correct-conciseness score. Larger penalties "
  + "apply to longer outputs when the model runs a new inference for each";

test("a passage is shown from its first full sentence to its last", () => {
  const view = wholeSentences(chunk);
  assert.ok(view.text.startsWith("Starting from Equation (2)"));
  assert.ok(view.text.endsWith("correct-conciseness score."));
  assert.equal(view.trimmedStart, true);
  assert.equal(view.trimmedEnd, true);
});

test("the highlighted evidence is never trimmed away", () => {
  const quote = "al., 2024a)). Starting";
  const view = wholeSentences(chunk, 0, quote.length);
  assert.ok(view.text.startsWith("al., 2024a))"));
  const tail = "a new inference for each";
  const at = chunk.indexOf(tail);
  assert.ok(wholeSentences(chunk, at, at + tail.length).text.endsWith(tail));
});

test("complete passages are unchanged", () => {
  const text = "The trial enrolled 1,023 adults. Walking increased by 33 minutes per week.";
  assert.deepEqual(wholeSentences(text), { text, start: 0, trimmedStart: false, trimmedEnd: false });
});
