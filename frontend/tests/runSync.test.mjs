import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const source = new URL("../src/studio/runSync.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(source, "utf8"), source.pathname);
const { mergeRun, shouldAdopt, latestWritingRun, isActive } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

const run = (id, status, cursor, extra = {}) => ({ id, status, cursor, task: "section_action", stages: [], ...extra });

test("a finished run is recorded even when it arrives after progress updates", () => {
  assert.equal(mergeRun(run("a", "running", 1), run("a", "completed", 3)).status, "completed");
  assert.equal(isActive(mergeRun(run("a", "running", 1), run("a", "completed", 3))), false);
});

test("stale responses never overwrite newer run state", () => {
  assert.equal(mergeRun(run("a", "running", 2), run("a", "running", 1)).cursor, 2);
  assert.equal(mergeRun(run("a", "completed", 3), run("a", "running", 2)).status, "completed");
  assert.equal(mergeRun(run("a", "cancelled", 2, { updated: "2026-12-02T10:00:01Z" }),
    run("a", "running", 2, { updated: "2026-12-02T10:00:00Z" })).status, "cancelled");
  // A different, older run never replaces the active one being followed.
  assert.equal(mergeRun(run("b", "pending", 0), run("a", "completed", 3)).id, "b");
});

test("a resumed run becomes active again", () => {
  assert.equal(mergeRun(run("a", "failed", 2, { reason: "ollama_timeout" }), run("a", "pending", 2)).status, "pending");
  assert.equal(mergeRun(run("a", "cancelled", 2), run("a", "running", 3)).status, "running");
});

test("older saved project copies are not adopted", () => {
  assert.equal(shouldAdopt(5, 4), false);
  assert.equal(shouldAdopt(5, 5), true);
  assert.equal(shouldAdopt(5, 6), true);
});

test("the editor follows the most recently updated writing run", () => {
  const runs = [{ id: "old", task: "manuscript", updated: "2026-12-01T10:00:00Z" }, { id: "fig", task: "figure", updated: "2026-12-01T12:00:00Z" },
    { id: "new", task: "section_action", updated: "2026-12-01T11:00:00Z" }];
  assert.equal(latestWritingRun(runs).id, "new");
});
