import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/studio/rewriteReasons.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const { REWRITE_REASONS, rewriteReason } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("every reason a rewrite can be refused for has a plain explanation", async () => {
  const worker = await readFile(new URL("../../backend/app/services/orchestra_runs.py", import.meta.url), "utf8");
  const start = worker.indexOf("async def revise_originality_passage");
  const end = worker.indexOf("def originality_issue_delta");
  const body = worker.slice(start, end);
  const codes = new Set([...body.matchAll(/decision\("([a-z_]+)"/g)].map(match => match[1]));
  for (const code of [...body.matchAll(/\{\s*"(invalid_agent_output)", "(unknown_citation)", "(truncated)", "(embedded_markup)", "(unverified_author_material)"\}/g)].flat().slice(1)) codes.add(code);
  for (const code of [...body.matchAll(/return \{\*\*base, "reason": "([a-z_]+)"\}/g)].map(match => match[1])) codes.add(code);
  codes.delete("legacy_section_revision_skipped");  // only the automatic loop produces this
  codes.delete("checks_passed_awaiting_approval");  // a passing proposal, not a refusal
  codes.delete("verified_improvement");  // the automatic loop's saved result; proposals never return it
  assert.ok(codes.size > 15);
  const missing = [...codes].filter(code => !REWRITE_REASONS[code]);
  assert.deepEqual(missing, []);
});

test("an unknown reason is still shown, never hidden", () => {
  assert.equal(rewriteReason("something_new"), "Not offered (something new).");
  assert.match(rewriteReason("evidence_not_fully_supported"), /could not confirm every statement/);
});
