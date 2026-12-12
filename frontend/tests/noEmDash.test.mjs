// CiteWise interface text uses commas, colons or full stops, never em dashes (U+2014).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

function files(dir) {
  return readdirSync(dir).flatMap(name => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : /\.(tsx?|css|html)$/.test(name) ? [path] : [];
  });
}

test("no em dash in interface source", () => {
  const offenders = files(new URL("../src", import.meta.url).pathname).filter(path => readFileSync(path, "utf8").includes("—"));
  assert.deepEqual(offenders, []);
});
