// Live check: Improve Writing never loses verified statements; Restore previous version undoes it (no reloads).
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
import { writeFileSync } from "node:fs";
const args = Object.fromEntries(process.argv.slice(2).reduce((p, v, i, a) => v.startsWith("--") ? [...p, [v.slice(2), a[i + 1]]] : p, []));
const results = []; const check = (n, ok, d = "") => { results.push({ n, ok: Boolean(ok), d }); console.log(`${ok ? "PASS" : "FAIL"} ${n}${d ? ` — ${d}` : ""}`); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
page.on("dialog", d => d.accept());
let navigations = 0; page.on("framenavigated", f => { if (f === page.mainFrame()) navigations += 1; });
const api = path => page.evaluate(async url => (await fetch(url, { credentials: "include" })).json(), `/api/v1/studio/projects/${args.project}${path}`);
const verified = async sectionId => {
  const { project } = await api("");
  const section = project.sections.find(s => s.id === sectionId);
  return project.claims.filter(c => c.sectionId === sectionId && ["Supported", "Partially supported"].includes(c.status) && c.text && section.body.includes(c.text));
};
try {
  await page.goto(`${args.base}/login`); await page.fill("#login-email, input[name=email]", args.email); await page.fill("#login-password, input[name=password]", "local-e2e-password");
  await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
  await page.goto(`${args.base}/studio?project=${args.project}`); await page.waitForTimeout(3000);
  await page.getByRole("button", { name: "Write", exact: true }).click(); await page.waitForTimeout(4000);
  const start = navigations;
  const { project } = await api("");
  const heads = await page.locator(".studio-document-section h2").allInnerTexts();
  const target = project.sections.findIndex(s => s.generated?.tally && s.body.split(/\s+/).length > 60 && !/Abstract|Conclusion|Keywords|References/i.test(s.title));
  const section = project.sections[target];
  const before = await verified(section.id);
  const beforeText = section.body;
  const runs = await api("/orchestra/runs");
  const sec = page.locator(".studio-document-section").nth(target);
  // --follow: an Improve run already started on this section (earlier attempt); follow it instead of starting another.
  const active = runs.find(r => ["pending", "running"].includes(r.status));
  const beforeRun = args.follow && active ? "none" : runs[0]?.id;
  if (!(args.follow && active)) { await sec.locator(".studio-section-menu summary").click(); await sec.getByRole("menuitem", { name: "Improve writing" }).click(); }
  const end = Date.now() + 40 * 60_000;
  while (Date.now() < end) {
    const latest = (await api("/orchestra/runs"))[0];
    if (latest && latest.id !== beforeRun && ["completed", "failed", "cancelled"].includes(latest.status)) { check("improve run finished", latest.status === "completed", `${latest.status} ${latest.reason ?? ""}`); break; }
    await page.waitForTimeout(8000);
  }
  await page.waitForTimeout(6000);
  const after = await verified(section.id);
  const { project: updated } = await api("");
  const snap = (updated.sectionHistory?.[section.id] ?? []).at(-1);
  if (snap) { before.splice(0, before.length, ...snap.claims.filter(c => ["Supported", "Partially supported"].includes(c.status) && c.text && snap.body.includes(c.text))); }
  const priorText = snap?.body ?? beforeText;
  const revision = updated.sections[target].generated?.revision;
  const lost = before.filter(o => !after.some(n => n.text === o.text || (n.passageIds ?? [n.passageId]).some(id => (o.passageIds ?? [o.passageId]).includes(id))));
  check("no previously verified statement was lost", lost.length === 0,
    `${heads[target]}: verified before ${before.length}, after ${after.length}; revision ${JSON.stringify(revision)}; words ${priorText.split(/\s+/).length} → ${updated.sections[target].body.split(/\s+/).length}`);
  const editor = await page.locator("textarea.studio-manuscript-text").nth(target).inputValue();
  check("editor shows the saved result without reload", editor === updated.sections[target].body);
  await sec.scrollIntoViewIfNeeded(); await page.screenshot({ path: `${args.shots}/3g-improve-result-light.png` });
  await sec.locator(".studio-section-menu summary").click();
  const restore = sec.getByRole("menuitem", { name: "Restore previous version" });
  check("restore previous version offered", await restore.count() > 0);
  if (await restore.count()) {
    await restore.click(); await page.waitForTimeout(5000);
    const restored = await page.locator("textarea.studio-manuscript-text").nth(target).inputValue();
    check("restore brings back the exact previous text", restored === priorText, `${restored.split(/\s+/).length} words`);
    await page.waitForTimeout(4000);
    const { project: saved } = await api("");
    check("restored version is saved", saved.sections[target].body === priorText);
  }
  check("no page reloads", navigations === start, `${navigations - start}`);
  writeFileSync(args.out.replace(/\.json$/, "-texts.json"), JSON.stringify({ before: priorText, improved: updated.sections[target].body, revision }, null, 2));
} catch (e) { check("improve/undo test completed", false, String(e).slice(0, 300)); }
finally { writeFileSync(args.out, JSON.stringify(results, null, 2)); await browser.close(); }
