// Browser walkthrough of the Plagiarism & Originality and Format stages with an isolated test project (no model calls).
// Usage: node scripts/ui-originality-format.mjs <base-url> <out-dir> [theme] [WxH] [project-id]
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const [base, out, theme = "light", size = "1440x900", project = "26782d53-c87d-4309-af39-9d658867c171"] = process.argv.slice(2);
const [width, height] = size.split("x").map(Number);
await mkdir(out, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
await context.addInitScript(value => {
  if (window === window.top && (location.protocol === "http:" || location.protocol === "https:")) {
    localStorage.setItem("citewise-theme", value);
  }
}, theme);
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
await page.getByRole("button", { name: "Plagiarism & Originality", exact: true }).click();
await page.waitForSelector(".studio-originality");
const again = page.getByRole("button", { name: /Check again|Check plagiarism/ });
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
for (const [name, title, columns] of [["ieee", "IEEE Conference", 2], ["lncs", "Springer LNCS", 1]]) {
  await page.getByRole("radio", { name: new RegExp(title) }).check();
  const final = page.getByRole("checkbox", { name: "Final validation" });
  if (!(await final.isChecked())) await final.check();
  await page.locator(`iframe.studio-format-frame[title^="${title}"]`).waitFor({ timeout: 90000 });
  await page.getByText(new RegExp(`${columns}-column body measured .* final check`)).waitFor({ timeout: 90000 });
  const frame = page.locator(".studio-format-frame");
  const href = page.getByRole("link", { name: "Download final PDF" });
  await href.waitFor();
  const preview = await context.request.get(new URL(await frame.getAttribute("src"), base).href);
  const download = await context.request.get(new URL(await href.getAttribute("href"), base).href);
  assert.ok(preview.ok() && download.ok());
  assert.deepEqual(await preview.body(), await download.body());
  await shot(`format-${name}`);
}
await page.getByRole("button", { name: "Continue to Review & Export" }).click();
await page.waitForSelector(".studio-readiness");
await page.waitForTimeout(1200);
await shot("review-export");
console.log(JSON.stringify({ captured: out, problems }, null, 1));
await browser.close();
assert.deepEqual(problems, []);
