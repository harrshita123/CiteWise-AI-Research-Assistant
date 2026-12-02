import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const asModule = text => `data:text/javascript;base64,${Buffer.from(text).toString("base64")}`;
const demo = name => new URL(`../src/demo/${name}`, import.meta.url);
const compiled = async name => (await transformWithOxc(await readFile(demo(name), "utf8"), demo(name).pathname)).code;
const fixtureModule = asModule((await compiled("researchFixtures.ts")).replace("./questions.json",
  asModule(`export default ${await readFile(demo("questions.json"), "utf8")}`)));
const stateModule = asModule((await compiled("localState.ts")).replaceAll("import.meta.env.MODE", '"recording"'));
const { preparedRecommendations, preparedAnswer } = await import(asModule(
  (await compiled("researchReplay.ts")).replace("./researchFixtures", fixtureModule).replace("./localState", stateModule)));
const { researchCases } = await import(fixtureModule);
const sample = "neves-2022";
const bundledChunks = JSON.parse(await readFile(new URL("../public/demo/sample-chunks-v2.json", import.meta.url), "utf8"));
globalThis.fetch = async path => {
  assert.equal(path, "/demo/sample-chunks-v2.json");
  return Response.json(bundledChunks);
};

test("prepared answers resolve every citation in their own evidence and retain source permissions", async () => {
  for (const [paperId, cases] of Object.entries(researchCases)) {
    for (const row of cases.filter(item => !item.followFrom)) {
      const outcome = await preparedAnswer(paperId, row.question, undefined, undefined, true);
      const evidence = [...outcome.sources, ...outcome.external_sources];
      for (const match of outcome.answer.matchAll(/\[([pe]\d+)\]/g)) {
        assert.ok(evidence.some(source => source.id === match[1]), row.id);
      }
      const disabled = await preparedAnswer(paperId, row.question, undefined, undefined, false);
      assert.equal(disabled.external_sources.length, 0);
      assert.doesNotMatch(disabled.answer, /\[e\d+\]/);
      if (row.external?.length) assert.match(disabled.answer, /External research is disabled/);
    }
  }
});

test("recommendations are paper-scoped, hide answered items and unlock contextual follow-ups", async () => {
  const comparison = researchCases[sample].find(row => row.id === "pdf-2");
  const followUp = researchCases[sample].find(row => row.followFrom === comparison.id);
  assert.ok(!preparedRecommendations(sample, []).some(row => row.id === followUp.id));
  const message = { id: "message", question: comparison.question };
  const contextual = preparedRecommendations(sample, [message], message.id);
  assert.equal(contextual[0].id, followUp.id);
  assert.ok(!contextual.some(row => row.id === comparison.id));
  assert.equal((await preparedAnswer(sample, followUp.question, undefined, undefined, true)).status, "insufficient_evidence");
  assert.equal((await preparedAnswer(sample, followUp.question, { messages: [message] }, message.id, true)).status, "answered");
  assert.equal((await preparedAnswer("doi:10.3390/bs15050574", comparison.question, undefined, undefined, true)).status, "insufficient_evidence");
});
