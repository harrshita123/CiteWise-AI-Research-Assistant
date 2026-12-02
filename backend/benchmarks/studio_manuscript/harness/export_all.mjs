// Fresh session: Review & Export every format. A file counts as FINAL only when no draft fallback was offered or used.
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
const [base, project, out] = process.argv.slice(2);
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true })).newPage();
const heads = {}; page.on("response", r => { if (r.url().includes("/orchestra/export")) heads[r.request().postDataJSON()?.format] = { status: r.status(), verification: r.headers()["x-citewise-verification"], unverifiedRefs: r.headers()["x-citewise-unverified-references"] ?? "0" }; });
await page.goto(`${base}/login`); await page.fill("#login-email, input[name=email]", "browser-new@example.com"); await page.fill("#login-password, input[name=password]", "local-e2e-password");
await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
await page.goto(`${base}/studio?project=${project}`); await page.waitForTimeout(3000);
await page.getByRole("button", { name: "Review & Export", exact: true }).click(); await page.waitForTimeout(4000);
console.log("status line:", await page.locator(".studio-stage-header p").first().innerText());
const draftMode = process.argv[5] === "draft";
for (const [label, ext, fmt] of [["Word (DOCX)", "docx", "docx"], ["LaTeX", "tex", "latex"], ["BibTeX", "bib", "bibtex"], ["Source archive", "zip", "archive"], ["PDF", "pdf", "pdf"], ["Markdown", "md", "markdown"]]) {
  const b = page.getByRole("button", { name: label, exact: true });
  if (!(await b.count())) { console.log(`${ext}: not offered`); continue; }
  const dl = page.waitForEvent("download", { timeout: draftMode ? 20_000 : 300_000 }).catch(() => null);
  await b.click(); let d = await dl;
  if (!d) await page.waitForTimeout(2000);
  const draftOffered = await page.getByRole("button", { name: "Export as draft with these marked" }).count();
  if (!d && draftMode && draftOffered) {
    const retry = page.waitForEvent("download", { timeout: 300_000 }).catch(() => null);
    await page.getByRole("button", { name: "Export as draft with these marked" }).click(); d = await retry;
  }
  if (d) await d.saveAs(`${out}/final.${ext}`);
  console.log(`${ext}: ${d ? "downloaded" : "FAILED"} http=${heads[fmt]?.status} verification=${heads[fmt]?.verification} unverifiedRefs=${heads[fmt]?.unverifiedRefs} draftFallbackOffered=${draftOffered > 0}`);
}
console.log("message:", (await page.locator("[role=status], [role=alert]").allInnerTexts()).join(" | ").slice(0, 300));
await browser.close();
