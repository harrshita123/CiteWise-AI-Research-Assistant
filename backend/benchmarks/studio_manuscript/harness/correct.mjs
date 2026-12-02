import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
import { writeFileSync } from "node:fs";
const args = Object.fromEntries(process.argv.slice(2).reduce((p, v, i, a) => v.startsWith("--") ? [...p, [v.slice(2), a[i + 1]]] : p, []));
const results = []; const check = (n, ok, d = "") => { results.push({ n, ok: Boolean(ok), d }); console.log(`${ok ? "PASS" : "FAIL"} ${n}${d ? ` — ${d}` : ""}`); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
page.on("dialog", d => d.accept());
try {
  await page.goto(`${args.base}/login`); await page.fill("#login-email, input[name=email]", args.email); await page.fill("#login-password, input[name=password]", "local-e2e-password");
  await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
  await page.goto(`${args.base}/studio?project=${args.project}`); await page.waitForTimeout(3000);
  await page.getByRole("button", { name: "Write", exact: true }).click(); await page.waitForTimeout(4000);
  const texts = () => page.locator("textarea.studio-manuscript-text").evaluateAll(n => n.map(x => x.value));
  const heads = await page.locator(".studio-document-section h2").allInnerTexts();
  const index = heads.indexOf(args.section); const before = await texts();
  const badge = page.locator(".studio-document-section").nth(index).locator("button.studio-confidence");
  await badge.click(); const fix = page.locator(".studio-confidence-popover").getByRole("button", { name: "Correct from evidence" });
  check("flagged issue offers Correct from evidence", await fix.count() > 0, (await page.locator(".studio-confidence-issue").first().innerText().catch(() => "")).replace(/\s+/g, " "));
  await page.screenshot({ path: `${args.shots}/3f-correct-from-evidence-light.png` });
  await fix.first().click();
  const end = Date.now() + 20 * 60_000; let text = "";
  while (Date.now() < end) { text = (await page.locator(".studio-progress").innerText().catch(() => "")).replace(/\s+/g, " "); if (/Ready for review|paused/.test(text) && !/Correcting/.test(text)) break; await page.waitForTimeout(5000); }
  await page.waitForTimeout(3000); const after = await texts();
  check("correction finished without reload", /Ready for review/.test(text), text);
  check("overstated sentence no longer in the section", !after[index].includes(args.wrong), after[index].slice(0, 400));
  check("other sections unchanged", before.every((t, i) => i === index || /References/i.test(heads[i]) || after[i] === t));
  writeFileSync(args.out.replace(/\.json$/, "-texts.json"), JSON.stringify({ before: before[index], corrected: after[index] }, null, 2));
  // Undo: Restore previous version must bring back the exact pre-correction text and save it.
  const sec = page.locator(".studio-document-section").nth(index);
  await sec.locator(".studio-section-menu summary").click();
  const restore = sec.getByRole("menuitem", { name: "Restore previous version" });
  check("restore previous version offered after correction", await restore.count() > 0);
  if (await restore.count()) {
    await restore.click(); await page.waitForTimeout(6000);
    const restored = (await texts())[index];
    check("undo restores the exact pre-correction text", restored === before[index], `${restored.split(/\s+/).length} words`);
    const saved = await page.evaluate(async url => (await (await fetch(url, { credentials: "include" })).json()).project, `/api/v1/studio/projects/${args.project}`);
    check("undo is saved on the server", saved.sections.find(s => s.title === args.section)?.body === before[index]);
  }
} catch (e) { check("correction test completed", false, String(e).slice(0, 300)); }
finally { writeFileSync(args.out, JSON.stringify(results, null, 2)); await browser.close(); }
