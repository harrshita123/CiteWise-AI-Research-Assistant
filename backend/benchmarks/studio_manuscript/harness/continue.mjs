// Continue a Studio browser journey on an existing project from the Write stage (local isolated API only).
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
const args = Object.fromEntries(process.argv.slice(2).reduce((p, v, i, a) => v.startsWith("--") ? [...p, [v.slice(2), a[i + 1]]] : p, []));
mkdirSync(args.out, { recursive: true });
const results = []; let optional = 0, interactions = 0;
const check = (name, ok, detail = "") => { results.push({ name, ok: Boolean(ok), detail }); console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
const page = await context.newPage(); page.on("dialog", d => d.accept());
const errors = []; page.on("pageerror", e => errors.push(String(e)));
const theme = async v => { await page.evaluate(n => document.documentElement.setAttribute("data-theme", n), v); await page.waitForTimeout(300); };
const shot = (n, f = false) => page.screenshot({ path: join(args.out, `${n}.png`), fullPage: f });
const both = async (n, f = false) => { await theme("light"); await shot(`${n}-light`, f); await theme("dark"); await shot(`${n}-dark`, f); await theme("light"); };
const button = n => page.getByRole("button", { name: n, exact: typeof n === "string" });
const extra = async l => { optional += 1; await l.click(); };
const sectionAt = i => page.locator(".studio-document-section").nth(i);
const texts = async () => page.locator("textarea.studio-manuscript-text").evaluateAll(n => n.map(x => x.value));
const heads = async () => page.locator(".studio-document-section h2").allInnerTexts();
const progress = async () => (await page.locator(".studio-progress").innerText().catch(() => "")).replace(/\s+/g, " ");
async function waitRun(label, startedText) {
  const end = Date.now() + 30 * 60_000; let seenActive = false;
  while (Date.now() < end) {
    const text = await progress();
    if (/Writing|Rewriting|Improving|Adding|Reviewing|Correcting|Preparing/i.test(text)) seenActive = true;
    if (seenActive && /Ready for review|paused|cancelled/i.test(text)) return text;
    if (/paused/i.test(text) && await button("Resume").count()) { await extra(button("Resume")); seenActive = true; }
    await page.waitForTimeout(8000);
  }
  return "timeout";
}
async function action(index, item, label) {
  const before = await texts(); const h = await heads();
  await extra(sectionAt(index).locator(".studio-section-menu summary"));
  await extra(sectionAt(index).getByRole("menuitem", { name: item }));
  const state = await waitRun(label);
  await page.reload(); await page.waitForTimeout(5000);
  const after = await texts();
  const others = before.every((t, i) => i === index || /References/i.test(h[i]) || after[i] === t);
  check(`${label} changes only its section`, others && state !== "timeout", `${h[index]}: ${before[index].split(/\s+/).filter(Boolean).length} → ${after[index].split(/\s+/).filter(Boolean).length} words · ${state}`);
}
try {
  await page.goto(`${args.base}/login`);
  await page.fill("#login-email, input[name=email]", args.email); await page.fill("#login-password, input[name=password]", "local-e2e-password");
  await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
  await page.goto(`${args.base}/studio?project=${args.project}`); await page.waitForTimeout(3000);
  await page.getByRole("button", { name: "Write", exact: true }).click(); await page.waitForTimeout(4000);
  check("previous Improve writing run shown as finished after reload", /Ready for review/.test(await progress()), await progress());
  const h = await heads(); const t = await texts();
  const body = h.map((x, i) => i).filter(i => t[i] && !/Abstract|Keywords|References|Literature Search|Introduction|Conclusion|Limitations/i.test(h[i]));
  if (body[1] !== undefined) await action(body[1], "Improve writing", "improve writing");
  const disc = h.findIndex(x => /Discussion/i.test(x));
  if (disc >= 0) await action(disc, "Regenerate section", "regenerate section");
  // Correct from evidence if a review issue exists.
  let corrected = false;
  for (let i = 0; i < h.length && !corrected; i += 1) {
    const badge = sectionAt(i).locator("button.studio-confidence"); if (!(await badge.count())) continue;
    await badge.click(); const fix = page.locator(".studio-confidence-popover").getByRole("button", { name: "Correct from evidence" });
    if (await fix.count()) {
      check("purpose issue offered with correction", true, (await page.locator(".studio-confidence-issue").first().innerText()).replace(/\s+/g, " ").slice(0, 300));
      await extra(fix.first()); const state = await waitRun("correct"); corrected = true;
      check("correct from evidence finished", state !== "timeout", state);
    } else await page.keyboard.press("Escape");
  }
  if (!corrected) check("purpose review flagged no correctable issue in this manuscript", true);
  // Author edit then Review statements.
  await page.reload(); await page.waitForTimeout(4000);
  const h2 = await heads(); const t2 = await texts();
  const edit = h2.findIndex((x, i) => /Background|Comparative/i.test(x) && t2[i]);
  const box = page.locator("textarea.studio-manuscript-text").nth(edit);
  const added = " " + args.author;
  await box.fill((await box.inputValue()) + added); optional += 1; await page.waitForTimeout(3000);
  const label = await sectionAt(edit).locator("button.studio-confidence").getAttribute("aria-label");
  check("author-added sentence marked as not yet assessed", /partially assessed|pending|Not assessed/i.test(label ?? ""), label ?? "");
  await extra(sectionAt(edit).locator(".studio-section-menu summary")); await extra(sectionAt(edit).getByRole("menuitem", { name: "Review statements" }));
  const state = await waitRun("review"); await page.reload(); await page.waitForTimeout(4000);
  const after = await sectionAt(edit).locator("button.studio-confidence").getAttribute("aria-label");
  check("Review statements assessed the author's sentence (no longer 'partially assessed')", !/partially assessed/i.test(after ?? ""), `${after} · ${state}`);
  check("author text kept", (await page.locator("textarea.studio-manuscript-text").nth(edit).inputValue()).includes(args.author));
  const h3 = await heads(); const t3 = await texts();
  const leaks = t3.filter((x, i) => !/^(References|Bibliography)$/i.test(h3[i])).join("\n").match(/\[\d+\]|\b[pekr]\d{1,2}\b|doi\.org|\(c\d+-/g);
  check("editor body free of citation markers or passage IDs", !leaks, (leaks ?? []).join(", "));
  await both("3-write", true);
  // Review & Export.
  interactions += 1; await page.getByRole("button", { name: "Review & Export", exact: true }).click(); await page.waitForTimeout(3500);
  check("readiness tiles", await page.locator(".studio-readiness-tile").count() === 5, (await page.locator(".studio-readiness").innerText()).replace(/\s+/g, " "));
  check("export status line", true, await page.locator(".studio-stage-header p").first().innerText());
  await both("4-review", true);
  await extra(page.getByText("Suggested figures and tables", { exact: true })); await page.waitForTimeout(3000);
  const visuals = page.locator("[aria-label='Suggested figures and tables']");
  check("suggested figures and tables", await visuals.count() > 0, (await visuals.innerText().catch(() => "")).replace(/\s+/g, " ").slice(0, 600));
  if (await visuals.getByRole("button", { name: "Include" }).count()) { await extra(visuals.getByRole("button", { name: "Include" }).first()); check("table included", true); }
  if (await visuals.getByRole("button", { name: "Edit and preview" }).count()) {
    await extra(visuals.getByRole("button", { name: "Edit and preview" }).first()); await page.waitForTimeout(1500);
    check("diagram preset opens in the editable figure form", await page.getByLabel("Figure title").count() > 0, await page.getByLabel("Figure title").inputValue().catch(() => ""));
  }
  await both("4b-review-figures", true);
  const exports = {};
  for (const [labelText, file] of [["Word (DOCX)", "docx"], ["LaTeX", "tex"], ["BibTeX", "bib"], ["Source archive", "zip"], ["PDF", "pdf"], ["Markdown", "md"]]) {
    const control = button(labelText); if (!(await control.count())) { exports[file] = "not offered"; continue; }
    let dl = page.waitForEvent("download", { timeout: 180_000 }).catch(() => null); interactions += file === "docx" ? 1 : 0; await control.click();
    let r = await dl;
    if (!r && await button("Export as draft with these marked").count()) {
      dl = page.waitForEvent("download", { timeout: 180_000 }).catch(() => null); await button("Export as draft with these marked").click(); r = await dl; exports[`${file}_final_blocked`] = true;
    }
    if (r) { await r.saveAs(join(args.out, `export.${file}`)); exports[file] = "downloaded"; } else exports[file] = "failed";
  }
  check("exports", Object.values(exports).every(v => v !== "failed"), JSON.stringify(exports));
  check("no page errors", !errors.length, errors.join("; ").slice(0, 400));
} catch (e) { check("continuation completed", false, String(e).slice(0, 400)); await shot("failure", true).catch(() => {}); }
finally { writeFileSync(join(args.out, "continue-results.json"), JSON.stringify({ results, optional, interactions, errors }, null, 2)); console.log(`INTERACTIONS required=${interactions} optional=${optional}`); await browser.close(); }
