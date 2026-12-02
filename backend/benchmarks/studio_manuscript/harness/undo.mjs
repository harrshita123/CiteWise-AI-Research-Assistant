// Undo-only check: Restore previous version brings back the server snapshot exactly and saves it (no model call).
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
import { writeFileSync } from "node:fs";
const args = Object.fromEntries(process.argv.slice(2).reduce((p, v, i, a) => v.startsWith("--") ? [...p, [v.slice(2), a[i + 1]]] : p, []));
const results = []; const check = (n, ok, d = "") => { results.push({ n, ok: Boolean(ok), d }); console.log(`${ok ? "PASS" : "FAIL"} ${n}${d ? ` — ${d}` : ""}`); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
let dialogs = 0; page.on("dialog", d => { dialogs += 1; d.accept(); });
const get = () => page.evaluate(async url => (await (await fetch(url, { credentials: "include" })).json()).project, `/api/v1/studio/projects/${args.project}`);
try {
  await page.goto(`${args.base}/login`); await page.fill("#login-email, input[name=email]", args.email); await page.fill("#login-password, input[name=password]", "local-e2e-password");
  await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
  await page.goto(`${args.base}/studio?project=${args.project}`); await page.waitForTimeout(3000);
  await page.getByRole("button", { name: "Write", exact: true }).click(); await page.waitForTimeout(4000);
  const project = await get();
  const index = project.sections.findIndex(s => s.title === args.section);
  const section = project.sections[index];
  const snapshot = project.sectionHistory?.[section.id]?.at(-1);
  check("server holds the pre-correction snapshot", snapshot && snapshot.body.includes(args.wrong), `${snapshot?.body.split(/\s+/).length} words`);
  const current = section.body;
  const sec = page.locator(".studio-document-section").nth(index);
  await sec.locator(".studio-section-menu summary").click();
  await sec.getByRole("menuitem", { name: "Restore previous version" }).click(); await page.waitForTimeout(6000);
  const shown = await page.locator("textarea.studio-manuscript-text").nth(index).inputValue();
  check("confirmation asked before restoring", dialogs === 1);
  check("undo restores the exact pre-correction text", shown === snapshot.body, `${current.split(/\s+/).length} → ${shown.split(/\s+/).length} words`);
  const saved = await get();
  check("undo is saved on the server", saved.sections[index].body === snapshot.body);
  check("restored statements match the snapshot", JSON.stringify(saved.claims.filter(c => c.sectionId === section.id).map(c => c.text).sort()) === JSON.stringify(snapshot.claims.map(c => c.text).sort()));
} catch (e) { check("undo test completed", false, String(e).slice(0, 300)); }
finally { writeFileSync(args.out, JSON.stringify(results, null, 2)); await browser.close(); }
