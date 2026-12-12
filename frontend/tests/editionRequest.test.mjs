// The edition choice posts JSON; without a JSON content type the server rejects the body (422).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

test("choosing an edition sends a JSON content type", () => {
  const source = readFileSync(new URL("../src/services/papersApi.ts", import.meta.url), "utf8");
  const body = source.slice(source.indexOf("export function choosePublicationEdition"), source.indexOf("export function choosePublicationEdition") + 400);
  assert.match(body, /"Content-Type": "application\/json"/);
});
