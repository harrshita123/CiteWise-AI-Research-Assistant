// Browser walkthrough of "Scientific claims to review" with an isolated test project (no model calls): detection, source
// comparison, PDF page links, a correction that fails the evidence rules and is discarded, stale-version protection, a
// correction that passes and is applied, the audit history, the originality recheck and the blocked submission download.
// The project must have one open scientific issue whose claim misattributes a finding (it is changed by this script).
// Usage: node scripts/ui-scientific-review.mjs <base-url> <out-dir> <project-id> [theme] [WxH]
// Env: UI_WRONG, UI_RIGHT (statements to try), UI_PAGE (PDF page of the supporting passage).
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { chromium } from "playwright";

const [base, out, project, theme = "light", size = "1440x900"] = process.argv.slice(2);
assert.ok(base && out && project, "usage: <base-url> <out-dir> <project-id> [theme] [WxH]");
const [width, height] = size.split("x").map(Number);
const wrong = process.env.UI_WRONG, right = process.env.UI_RIGHT, pdfPage = process.env.UI_PAGE;
assert.ok(wrong && right && pdfPage, "set UI_WRONG, UI_RIGHT and UI_PAGE");
await mkdir(out, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
await context.addInitScript(value => {
  if (window === window.top && (location.protocol === "http:" || location.protocol === "https:")) localStorage.setItem("citewise-theme", value);
}, theme);
const page = await context.newPage();
const problems = [], steps = [];
page.on("pageerror", error => problems.push(error.message));
page.on("console", message => {
  if (message.type() === "error" && !/Failed to load resource|status of 409/.test(message.text())) problems.push(message.text());
});
const panel = page.locator(".studio-originality-scientific");
const shot = async (name, target = panel) => {
  await target.scrollIntoViewIfNeeded();
  const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  if (wide > 1) problems.push(`${name}: horizontal overflow ${wide}px`);
  await page.screenshot({ path: `${out}/${name}-${theme}-${width}.png` });
  steps.push(name);
};
const api = path => new URL(`/api/v1/studio/projects/${project}${path}`, base).href;
const origin = { Origin: new URL(base).origin };

await page.goto(`${base}/login`);
await page.fill("input[name=email]", "browser-new@example.com");
await page.fill("input[name=password]", "local-e2e-password");
await Promise.all([page.waitForURL(url => !url.pathname.startsWith("/login")), page.click("button[type=submit]")]);
await page.goto(`${base}/studio?project=${project}`);
await page.getByRole("button", { name: "Originality Check", exact: true }).click();
await page.waitForSelector(".studio-originality");
await page.getByRole("button", { name: /Check again|Check originality/ }).click();
await page.waitForFunction(() => !document.body.innerText.includes("Checking…"), null, { timeout: 90000 });

// Detection and source comparison: the flagged claim, the rule in plain language and what the approved source says.
await panel.waitFor();
await panel.getByRole("heading", { name: /Flagged claim/ }).first().waitFor();
await panel.getByRole("heading", { name: "What the approved source says" }).waitFor();
await shot("scientific-detected");
const sourceLink = panel.getByRole("link", { name: `Open PDF page ${pdfPage}` }).first();
const href = await sourceLink.getAttribute("href");
assert.match(href, new RegExp(`#page=${pdfPage}$`));
const pdf = await context.request.get(new URL(href, base).href);
assert.ok(pdf.ok(), "the PDF behind the page link opens");
assert.equal(pdf.headers()["content-type"], "application/pdf");

// A wording that still misattributes the finding fails the evidence rules and is discarded; nothing is saved.
await panel.getByRole("button", { name: "Correct this claim" }).click();
const form = page.getByRole("form", { name: "Correct this statement" });
await form.locator("textarea").fill(wrong);
await form.getByRole("button", { name: "Check against the passage" }).click();
await form.locator("div[role=alert]").waitFor();
await shot("correction-failed", form);
await form.getByRole("button", { name: "Discard" }).click();
await form.waitFor({ state: "detached" });
await panel.getByRole("button", { name: "Correct this claim" }).waitFor();

// A faithful wording: find the supporting passage, check it and preview the resulting section.
await panel.getByRole("button", { name: "Correct this claim" }).click();
await form.locator("textarea").fill(right);
await form.getByRole("button", { name: "Find supporting passages" }).click();
await form.locator(".studio-correction-passage").first().waitFor();
const passage = form.locator(".studio-correction-passage", { hasText: `page ${pdfPage}` }).first();
await (await passage.count() ? passage : form.locator(".studio-correction-passage").first()).locator("input").check();
await form.getByRole("button", { name: "Check against the passage" }).click();
await form.getByText("not an independent scientific review").waitFor();
await shot("correction-preview", form);

// Stale protection: another session saves a newer version before Apply; the browser copy is not written over it.
const current = await (await context.request.get(api(""))).json();
const saved = await context.request.post(api("/save"), { headers: origin, data: { version: current.version, project: current.project } });
assert.ok(saved.ok());
await form.getByRole("button", { name: "Apply correction" }).click();
await form.locator("p[role=alert]").waitFor();
const staleText = await form.locator("p[role=alert]").innerText();
await shot("correction-stale", form);
const afterStale = await (await context.request.get(api(""))).json();
assert.equal(afterStale.project.scientificReview.issues.filter(row => row.status === "open").length, 1, "nothing applied while stale");

// Reload the newer version and apply: the issue closes, the audit records the author edit and similarity is rechecked.
await page.reload();
await page.getByRole("button", { name: "Originality Check", exact: true }).click();
await panel.waitFor();
await panel.getByRole("button", { name: "Correct this claim" }).click();
await form.locator("textarea").fill(right);
await form.getByRole("button", { name: "Find supporting passages" }).click();
await form.locator(".studio-correction-passage").first().waitFor();
await (await passage.count() ? passage : form.locator(".studio-correction-passage").first()).locator("input").check();
await form.getByRole("button", { name: "Check against the passage" }).click();
await form.getByRole("button", { name: "Apply correction" }).click();
await form.waitFor({ state: "detached", timeout: 90000 });
await page.waitForFunction(() => !document.body.innerText.includes("Checking…"), null, { timeout: 90000 });
await panel.getByText(/Correction history \(\d+\)/).click();
const history = panel.locator(".studio-correction-history");
await history.first().waitFor();
const audit = await history.first().innerText();
assert.match(audit, /evidence rules|Corrected/i);
await shot("correction-audit", history.first());
await shot("originality-after", page.locator(".studio-originality"));
const stored = await (await context.request.get(api(""))).json();
const issue = stored.project.scientificReview.issues[0];
assert.notEqual(issue.status, "open");
const claim = stored.project.claims.find(row => row.id === issue.claimId);
assert.equal(claim.text, right);
assert.equal(claim.checkMethod, "deterministic_evidence_rules");

// Formatting: previews compile, but this manuscript still has unresolved similarity, so the submission PDF is withheld.
await page.getByRole("button", { name: "Continue to Format" }).click();
await page.waitForSelector(".studio-format");
const blocked = {};
for (const [name, title] of [["ieee", "IEEE Conference"], ["lncs", "Springer LNCS"]]) {
  await page.getByRole("radio", { name: new RegExp(title) }).check();
  const final = page.getByRole("checkbox", { name: "Final validation" });
  if (!(await final.isChecked())) await final.check();
  await page.locator(`iframe.studio-format-frame[title^="${title}"]`).waitFor({ timeout: 90000 });
  // Final validation either runs and reports blocking issues, or is refused (unverified references) and the earlier
  // draft stays on screen, labelled as a draft. It is never shown as a final check that it was not.
  const finalRun = page.getByText("final check"), refused = page.getByText("final validation has not run on it");
  await finalRun.or(refused).first().waitFor({ timeout: 90000 });
  if (await refused.count()) assert.equal(await page.getByText(/· draft check$/).count(), 1);
  else await page.locator(".studio-format-issues").getByRole("heading", { name: /Must fix/ }).waitFor();
  await page.getByText("Complete final validation to download the submission PDF.").waitFor();
  assert.equal(await page.getByRole("link", { name: "Download final PDF" }).count(), 0);
  const frame = await page.locator(".studio-format-frame").getAttribute("src");
  const direct = await context.request.get(new URL(frame.replace(/(\?.*)?$/, "?download=1"), base).href);
  blocked[name] = direct.status();
  assert.equal(direct.status(), 409);
  await shot(`format-${name}-blocked`, page.locator(".studio-format"));
}
console.log(JSON.stringify({ captured: out, steps, staleText, audit: audit.slice(0, 300), blocked, problems }, null, 1));
await browser.close();
assert.deepEqual(problems, []);
