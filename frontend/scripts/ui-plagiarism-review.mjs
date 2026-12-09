// Browser walkthrough of Plagiarism & Originality and the section workspace with an isolated test project (no model calls).
// Usage: node scripts/ui-plagiarism-review.mjs <base-url> <out-dir> [theme] [WxH] [project-id] [--edit] [--pdf]
// --edit saves a one-word revision of the first section under review and rechecks the manuscript (writes to the test database).
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { chromium } from "playwright";

const args = process.argv.slice(2);
const edit = args.includes("--edit");
const checkPdf = args.includes("--pdf");
const [base, out, theme = "light", size = "1440x900", project = "26782d53-c87d-4309-af39-9d658867c171"] = args.filter(arg => arg !== "--edit" && arg !== "--pdf");
const [width, height] = size.split("x").map(Number);
await mkdir(out, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
await context.addInitScript(value => {
  if (window === window.top && (location.protocol === "http:" || location.protocol === "https:")) localStorage.setItem("citewise-theme", value);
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
await page.getByRole("tab", { name: /Overview/ }).waitFor();
assert.equal(await page.getByRole("tab", { name: /Overview/ }).getAttribute("aria-selected"), "true");
assert.equal(await page.getByText(/[a-z]+_[a-z]+/).filter({ hasNot: page.locator("table") }).count(), 0, "internal codes shown");
await page.locator(".studio-section-review").waitFor();
await shot("plagiarism-overview");
const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download report (Markdown)" }).click()]);
assert.match(download.suggestedFilename(), /^plagiarism-report-[a-z0-9-]+\.md$/);
const reportText = await readFile(await download.path(), "utf8");
assert.match(reportText, /^# Plagiarism & Originality report/);
assert.match(reportText, /## Sections/);
await writeFile(`${out}/${download.suggestedFilename()}`, reportText);

if (checkPdf) {
  const [response, pdf] = await Promise.all([
    page.waitForResponse(response => response.url().endsWith("/originality/report.pdf") && response.ok()),
    page.waitForEvent("download", { timeout: 60000 }),
    page.getByRole("button", { name: "Download report (PDF)", exact: true }).click(),
  ]);
  assert.equal(response.headers()["content-type"], "application/pdf");
  assert.equal(response.headers()["cache-control"], "private, no-store");
  assert.match(pdf.suggestedFilename(), /^plagiarism-report-[a-z0-9-]+\.pdf$/);
  assert.equal((await readFile(await pdf.path())).subarray(0, 5).toString(), "%PDF-");
  await pdf.saveAs(out + "/" + pdf.suggestedFilename());
}

await page.getByRole("button", { name: /^Need review/ }).click();
const reviewRows = await page.locator(".studio-section-review > li").count();
await page.getByRole("button", { name: /^Ready/ }).click();
const readyRows = await page.locator(".studio-section-review > li").count();
await page.getByRole("button", { name: /^All/ }).click();
assert.equal(await page.locator(".studio-section-review > li").count(), reviewRows + readyRows + await page.locator(".studio-section-review > li .studio-review-chip", { hasText: /^Not checked$/ }).count());

await page.getByText("Details", { exact: true }).click();
await shot("plagiarism-details");
await page.getByText("Details", { exact: true }).click();

await page.locator(".studio-section-review > li .studio-button").first().click();
await page.waitForSelector(".studio-workspace");
assert.equal(await page.evaluate(() => document.activeElement?.id), "workspace-title");
await shot("section-workspace");
const marks = page.locator(".studio-workspace-reading mark");
if (await marks.count() > 1) {
  await page.getByRole("button", { name: "Next issue" }).click();
  assert.match(await page.locator(".studio-workspace-nav [role=status]").innerText(), /Issue 2 of/);
}
if (await marks.count()) {
  await page.getByRole("button", { name: "Edit sentence" }).click();
  const box = page.locator(".studio-workspace-editor");
  await box.waitFor();
  await page.waitForFunction(() => { const node = document.querySelector(".studio-workspace-editor"); return node && node.selectionEnd > node.selectionStart; });
  const [start, end] = await box.evaluate(node => [node.selectionStart, node.selectionEnd]);
  assert.ok(end > start, "the sentence is selected");
  await shot("section-workspace-edit");
  if (edit) {
    await box.evaluate((node, range) => {
      const value = `${node.value.slice(0, range[0])}In summary, ${node.value.slice(range[0])}`;
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(node, value);
      node.dispatchEvent(new Event("input", { bubbles: true }));
    }, [start, end]);
    await page.getByText("Unsaved changes.").waitFor();
    const unexpected = dialog => { problems.push(`unexpected dialog: ${dialog.message()}`); void dialog.dismiss(); };
    page.on("dialog", unexpected);
    await page.getByRole("button", { name: "Save and recheck" }).click();
    await page.locator(".studio-workspace-compare").waitFor({ timeout: 90000 });
    assert.ok(await page.locator(".studio-diff ins").count() >= 1);
    page.off("dialog", unexpected);
    await page.locator(".studio-workspace-compare").scrollIntoViewIfNeeded();
    await shot("section-workspace-compare");
    // The restored text must reach the server (the editor autosaves after a short pause).
    const saved = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith("/save") && response.ok(),
      { timeout: 15000 });
    page.once("dialog", dialog => void dialog.accept());
    await page.getByRole("button", { name: "Restore previous version" }).first().click();
    await page.waitForFunction(() => !document.querySelector(".studio-workspace-compare"));
    await saved;
  } else {
    await page.getByRole("button", { name: "Show highlights" }).click();
  }
}
await page.getByRole("button", { name: "← All sections" }).click();
await page.getByRole("tab", { name: /Matching content/ }).click();
const row = page.locator(".studio-originality-section.has-issues .studio-originality-row").first();
if (await row.count()) {
  await row.click();
  await page.locator(".studio-originality-text mark").first().click();
  await page.waitForSelector(".studio-originality-compare");
  await page.locator(".studio-originality-compare").scrollIntoViewIfNeeded();
}
await shot("plagiarism-matching");
await page.getByRole("tab", { name: /Matching content/ }).focus();
await page.keyboard.press("ArrowRight");
assert.equal(await page.getByRole("tab", { name: /Scientific review/ }).getAttribute("aria-selected"), "true");
await page.waitForTimeout(300);
await shot("plagiarism-scientific");

await browser.close();
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
console.log(`ok ${theme} ${size}: ${reviewRows} need review, ${readyRows} ready`);
