// Browser walkthrough of the Originality Check and Format stages with an isolated test project (no model calls).
// Usage: node scripts/ui-originality-format.mjs <base-url> <out-dir> [theme] [WxH] [project-id]
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const [base, out, theme = "light", size = "1440x900", project = "26782d53-c87d-4309-af39-9d658867c171"] = process.argv.slice(2);
const [width, height] = size.split("x").map(Number);
await mkdir(out, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
await context.addInitScript(value => localStorage.setItem("citewise-theme", value), theme);
const page = await context.newPage();
const problems = [];
page.on("pageerror", error => problems.push(error.message));
page.on("console", message => { if (message.type() === "error" && !/Failed to load resource/.test(message.text())) problems.push(message.text()); });
const shot = async name => {
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  if (wide > 1) problems.push(`${name}: horizontal overflow ${wide}px`);
  await page.screenshot({ path: `${out}/${name}-${theme}-${width}.png`, fullPage: process.env.UI_FULL === "1" });
};
await page.goto(`${base}/login`);
await page.fill("input[name=email]", "browser-new@example.com");
await page.fill("input[name=password]", "local-e2e-password");
await Promise.all([page.waitForURL(url => !url.pathname.startsWith("/login")), page.click("button[type=submit]")]);
await page.goto(`${base}/studio?project=${project}`);
await page.getByRole("button", { name: "Originality Check", exact: true }).click();
await page.waitForSelector(".studio-originality");
const again = page.getByRole("button", { name: /Check again|Check originality/ });
await again.click();
await page.waitForFunction(() => !document.body.innerText.includes("Checking…"), null, { timeout: 60000 });
await page.waitForTimeout(500);
await shot("originality-report");
const row = page.locator(".studio-originality-section.has-issues .studio-originality-row").first();
if (await row.count()) {
  await row.click();
  await page.locator(".studio-originality-text mark").first().click();
  await page.waitForSelector(".studio-originality-compare");
  await page.locator(".studio-originality-compare").scrollIntoViewIfNeeded();
  await shot("originality-compare");
}
await page.getByRole("button", { name: "Continue to Format" }).click();
await page.waitForSelector(".studio-format");
await page.waitForSelector(".studio-format-frame, .studio-format-empty", { timeout: 90000 });
await page.waitForFunction(() => !document.body.innerText.includes("Formatting…"), null, { timeout: 90000 });
await page.waitForTimeout(2500);
await shot("format-ieee");
await page.getByLabel(/Springer LNCS/).check();
await page.waitForFunction(() => !document.body.innerText.includes("Formatting…") && !document.body.innerText.includes("Applying"), null, { timeout: 90000 });
await page.waitForTimeout(2500);
await shot("format-lncs");
await page.getByRole("button", { name: "Continue to Review & Export" }).click();
await page.waitForSelector(".studio-readiness");
await page.waitForTimeout(1200);
await shot("review-export");
console.log(JSON.stringify({ captured: out, problems }, null, 1));
await browser.close();
