import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/studio/restoration.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const { recoveryKey, savedOutline } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("an unchanged evidence search is recognised regardless of approval order", () => {
  assert.equal(recoveryKey("Topic ", ["b", "a"], 8), recoveryKey("Topic", ["a", "b"], 8));
  assert.notEqual(recoveryKey("Topic", ["a", "b"], 8), recoveryKey("Topic", ["a", "b", "c"], 8));
  assert.notEqual(recoveryKey("Topic", ["a"], 8), recoveryKey("Other topic", ["a"], 8));
  assert.notEqual(recoveryKey("Topic", ["a"], 8), recoveryKey("Topic", ["a"], 5));
});

test("a reopened project shows its saved outline instead of waiting for preparation", () => {
  assert.deepEqual(savedOutline({ preparedOutline: ["Abstract", "Introduction"], sections: [] }), ["Abstract", "Introduction"]);
  assert.deepEqual(savedOutline({ sections: [{ title: "Introduction", body: "Text." }, { title: "Methods", body: " " }] }),
    ["Introduction"]);
  assert.deepEqual(savedOutline({ preparedOutline: [], sections: [] }), []);
});
