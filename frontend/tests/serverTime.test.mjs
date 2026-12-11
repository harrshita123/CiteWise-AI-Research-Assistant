import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const file = new URL("../src/utils/serverTime.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(file, "utf8"), file.pathname);
const { serverTime } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("a zone-less server timestamp is read as UTC, a zoned one as given", () => {
  assert.equal(serverTime("2026-12-11T10:05:31.244"), Date.UTC(2026, 11, 11, 10, 5, 31, 244));
  assert.equal(serverTime("2026-12-11T10:05:31Z"), Date.UTC(2026, 11, 11, 10, 5, 31));
  assert.equal(serverTime("2026-12-11T15:35:31+05:30"), Date.UTC(2026, 11, 11, 10, 5, 31));
  assert.ok(Number.isNaN(serverTime(null)));
});
