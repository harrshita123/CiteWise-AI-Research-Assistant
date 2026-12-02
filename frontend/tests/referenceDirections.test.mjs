import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const url = new URL("../src/studio/referenceDirections.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(url, "utf8"), url.pathname);
const { referencePlanFor } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("a selected idea supplies a study approach and hypothesis while preserving author edits", () => {
  const source = { id: "source", title: "Water sampling" };
  const idea = { topic: "Seasonal variation in stream sediment monitoring", paperType: "Methodology",
    gap: "Which seasons have comparable observations?", approach: "Compare the monitoring intervals.",
    contribution: "A map of sampling intervals." };
  const project = { topic: idea.topic, contribution: "An author-written contribution", sections: [], gaps: [] };
  const first = referencePlanFor(project, source, idea);
  assert.equal(first.direction, idea.approach);
  assert.equal(first.contribution, project.contribution);
  assert.equal(first.paperType, "Methodology");
  assert.equal(first.gaps[0].kind, "Potential gap");
  assert.equal(first.gaps[0].sourceId, source.id);
  assert.deepEqual(referencePlanFor({ ...project, ...first }, source, idea), {});
  const custom = referencePlanFor({ ...project, ...first, topic: "A different question" }, source);
  assert.equal(custom.direction, "");
  assert.equal(custom.contribution, project.contribution);
  assert.deepEqual(custom.gaps, []);
});
