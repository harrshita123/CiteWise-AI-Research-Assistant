import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import test from "node:test";

const read = path => readFile(new URL(path, import.meta.url), "utf8");

test("prepared manuscript and Q&A prose contain no em dashes", async () => {
  for (const kind of ["rag", "social"]) {
    const project = JSON.parse(await read(`../public/demo/${kind}-project-v3.json`));
    for (const field of ["topic", "problem", "objectives", "direction", "researchQuestions"]) {
      assert.doesNotMatch(project[field] ?? "", /\u2014/u, `${kind} ${field}`);
    }
    for (const section of project.sections) {
      if (section.generated?.state !== "references") assert.doesNotMatch(section.body, /\u2014/u, `${kind} ${section.title}`);
    }
  }
  const questions = JSON.parse(await read("../src/demo/questions.json"));
  assert.doesNotMatch(JSON.stringify(questions), /\u2014/u);
});

test("authored React copy contains no em dashes", async () => {
  const root = new URL("../src/", import.meta.url);
  for (const file of await readdir(root, { recursive: true })) {
    if (!file.endsWith(".tsx")) continue;
    assert.doesNotMatch(await read(`../src/${file}`), /\u2014/u, file);
  }
});
