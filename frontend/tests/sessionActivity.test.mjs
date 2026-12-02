import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { transformWithOxc } from "vite";

const source = new URL("../src/services/activity.ts", import.meta.url);
const { code } = await transformWithOxc(await readFile(source, "utf8"), source.pathname);
const { noteInteraction, recentlyActive, ACTIVE_WINDOW_MS, safeReturnPath, loginReturning, installActivityTracking } =
  await import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);

test("only requests soon after keyboard, pointer or scroll input count as activity", () => {
  assert.equal(recentlyActive(1_000), false, "a tab that was never used does not renew the session");
  noteInteraction(10_000);
  assert.equal(recentlyActive(10_000 + ACTIVE_WINDOW_MS), true);
  assert.equal(recentlyActive(10_001 + ACTIVE_WINDOW_MS), false, "polling after the window does not renew");
});

test("activity listeners are passive and cover the usual input events", () => {
  const seen = [];
  installActivityTracking({ addEventListener: (type, _listener, options) => seen.push([type, options.passive]) });
  assert.deepEqual(seen.map(([type]) => type).sort(), ["keydown", "pointerdown", "scroll", "touchstart", "wheel"]);
  assert.ok(seen.every(([, passive]) => passive));
});

test("sign-in returns only to workspace pages of this app", () => {
  assert.equal(safeReturnPath("/studio?project=p1"), "/studio?project=p1");
  assert.equal(safeReturnPath("/research"), "/research");
  for (const unsafe of ["//evil.example/studio", "https://evil.example", "/\\evil", "/login", "/", null, ""]) {
    assert.equal(safeReturnPath(unsafe), null, String(unsafe));
  }
  assert.equal(loginReturning({ pathname: "/studio", search: "?project=p1" }), "/login?next=%2Fstudio%3Fproject%3Dp1");
  assert.equal(loginReturning({ pathname: "/unknown", search: "" }), "/login");
});
