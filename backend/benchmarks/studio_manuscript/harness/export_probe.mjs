import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
const [base, project, out] = process.argv.slice(2);
const browser = await chromium.launch({ channel: "chrome", headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
const page = await ctx.newPage();
const reqs = []; page.on("request", r => { if (r.url().includes("/api/")) reqs.push(`${r.method()} ${new URL(r.url()).pathname}`); });
page.on("response", r => { if (r.url().includes("/api/") && r.status() >= 400) reqs.push(`  -> ${r.status()} ${new URL(r.url()).pathname}`); });
page.on("console", m => { if (m.type() === "error") reqs.push("console: " + m.text().slice(0, 200)); });
page.on("dialog", d => { reqs.push("dialog: " + d.message()); d.accept(); });
await page.goto(`${base}/login`); await page.fill("#login-email, input[name=email]", "browser-new@example.com"); await page.fill("#login-password, input[name=password]", "local-e2e-password");
await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
await page.goto(`${base}/studio?project=${project}`); await page.waitForTimeout(3000);
await page.getByRole("button", { name: "Review & Export", exact: true }).click(); await page.waitForTimeout(4000);
if (process.argv[5] === "figures") {
  await page.getByText("Suggested figures and tables", { exact: true }).click(); await page.waitForTimeout(3000);
  const visuals = page.locator("[aria-label='Suggested figures and tables']");
  if (await visuals.getByRole("button", { name: "Include" }).count()) await visuals.getByRole("button", { name: "Include" }).first().click();
  if (await visuals.getByRole("button", { name: "Edit and preview" }).count()) { await visuals.getByRole("button", { name: "Edit and preview" }).first().click(); await page.waitForTimeout(1500); }
  console.log("figure form open:", await page.getByLabel("Figure title").count());
}
const btn = page.getByRole("button", { name: "Word (DOCX)", exact: true });
console.log("docx buttons:", await btn.count(), "enabled:", await btn.first().isEnabled().catch(() => "n/a"));
reqs.length = 0;
const dl = page.waitForEvent("download", { timeout: 90_000 }).catch(e => null);
await btn.first().click();
const d = await dl;
console.log("download:", d ? d.suggestedFilename() : "none");
if (d) await d.saveAs(out + "/probe.docx");
console.log("messages:", (await page.locator(".studio-review [role=status], .studio-message, .studio-error, [role=alert]").allInnerTexts()).join(" | ").slice(0, 400));
console.log(reqs.join("\n"));
await page.screenshot({ path: out + "/export-probe.png", fullPage: true });
await browser.close();
