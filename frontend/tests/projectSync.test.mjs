import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const url = new URL("../src/studio/projectSync.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(url, "utf8"), url.pathname);
const { mergeProjects } = await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("projects from a different device load and new local projects remain available to sync", () => {
  const remote = { project: { id: "remote", updated: "a", title: "On account" }, version: 9 };
  const local = { id: "local", updated: "b", title: "Browser only" };
  const result = mergeProjects([local], [remote], {});
  assert.deepEqual(result.projects, [local, remote.project]);
  assert.deepEqual(result.ledger, { remote: { version: 9, updated: "a" } });
});

test("pending offline edits preserve their base version and crossed edits stay separate", () => {
  const current = { id: "project", updated: "b", title: "Local update" };
  const prior = { project: { id: "project", updated: "a", title: "Previous" }, version: 3 };
  const ledger = { project: { version: 3, updated: "a" } };
  assert.deepEqual(mergeProjects([current], [prior], ledger).ledger, ledger);
  const newServer = { project: { id: "project", updated: "c", title: "Remote update" }, version: 4 };
  const conflict = mergeProjects([current], [newServer], ledger);
  assert.deepEqual(conflict.projects, [current]);
  assert.deepEqual([...conflict.conflicts], ["project"]);
  assert.deepEqual(mergeProjects([prior.project], [newServer], ledger).projects, [newServer.project]);
});
