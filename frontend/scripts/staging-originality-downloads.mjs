// Staging check of originality report downloads against a running CiteWise API (no model calls).
// Usage: node scripts/staging-originality-downloads.mjs <base-url> <state-json> <out-dir> [--pdf] [--queue]
//   default  sign in, run a real check in the browser, download the Markdown report, check anonymous and other-account access
//   --pdf    also download the PDF report in the browser and two PDFs at the same time
//   --queue  only send four simultaneous PDF requests (run while the compiler is held busy): three wait, one is refused
// Every downloaded file and the report it should describe are written to <out-dir> for independent verification.
import assert from "node:assert/strict";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { chromium } from "playwright";

const args = process.argv.slice(2);
const flags = new Set(args.filter(arg => arg.startsWith("--")));
const [base, statePath, out] = args.filter(arg => !arg.startsWith("--"));
const state = JSON.parse(await readFile(statePath, "utf8"));
const api = `${base}/api/v1/studio/projects/${state.project}/originality`;
await mkdir(out, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const problems = [];

async function signedIn(login) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
  const page = await context.newPage();
  page.on("pageerror", error => problems.push(error.message));
  await page.goto(`${base}/login`);
  await page.fill("input[name=email]", login.email);
  await page.fill("input[name=password]", login.password);
  await Promise.all([page.waitForURL(url => !url.pathname.startsWith("/login")), page.click("button[type=submit]")]);
  return { context, page };
}

const timed = async work => { const start = performance.now(); const value = await work(); return [value, Math.round(performance.now() - start)]; };

const { context, page } = await signedIn(state.owner);

if (flags.has("--queue")) {
  const results = await Promise.all([0, 1, 2, 3].map(() => timed(() => context.request.post(`${api}/report.pdf`, { timeout: 180000 }))));
  const rows = await Promise.all(results.map(async ([response, ms]) => ({ status: response.status(), ms,
    retryAfter: response.headers()["retry-after"] ?? null, pdf: response.ok() && (await response.body()).subarray(0, 5).toString() === "%PDF-" })));
  console.log(JSON.stringify({ queue: rows }));
  assert.deepEqual(rows.map(row => row.status).sort(), [200, 200, 200, 429], "one running and two waiting are accepted, the fourth is refused");
  assert.ok(rows.filter(row => row.status === 200).every(row => row.pdf));
  assert.equal(rows.find(row => row.status === 429).retryAfter, "30", "the refused request says when to retry");
  await writeFile(`${out}/queue.json`, JSON.stringify(rows, null, 1));
  await browser.close();
  process.exit(0);
}

await page.goto(`${base}/studio?project=${state.project}`);
await page.getByRole("button", { name: "Plagiarism & Originality", exact: true }).click();
await page.getByRole("button", { name: "Check plagiarism" }).click();
await page.getByRole("tab", { name: /Overview/ }).waitFor({ timeout: 120000 });
const report = await (await context.request.get(api)).json();
assert.equal(report.status, "revision_required", `the copied sentence must need review, got ${report.status}`);
assert.ok(report.matches.some(row => row.source?.page === 5 && row.review === "open"), "the open match points to page 5 of the source PDF");
assert.equal(report.model_calls, 0);
await writeFile(`${out}/report.json`, JSON.stringify(report, null, 1));
await page.screenshot({ path: `${out}/overview.png`, fullPage: true });

// The review workflow, captured for manual inspection: matching text, the source comparison, the section editor and
// the scientific review.
await page.getByRole("tab", { name: /Matching content/ }).click();
await page.locator(".studio-originality-section.has-issues .studio-originality-row").first().click();
await page.locator(".studio-originality-text mark").first().click();
const comparison = page.getByRole("article", { name: "Side-by-side comparison" });
await comparison.waitFor();
assert.match(await comparison.innerText(), /Page \d+/, "the source page is shown beside the matched text");
await page.screenshot({ path: `${out}/matching-content.png`, fullPage: true });
await comparison.getByRole("button", { name: "Edit in section editor" }).click();
await page.getByRole("complementary", { name: "Source and explanation" }).waitFor();
await page.screenshot({ path: `${out}/section-editor.png`, fullPage: true });
await page.getByRole("button", { name: "← All sections" }).click();
await page.getByRole("tab", { name: /Scientific review/ }).click();
await page.screenshot({ path: `${out}/scientific-review.png`, fullPage: true });
await page.getByRole("tab", { name: /Overview/ }).click();

const [markdown] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: "Download report (Markdown)" }).click()]);
const text = await readFile(await markdown.path(), "utf8");
assert.match(text, /^# Plagiarism & Originality report/);
assert.ok(text.includes(`| Unresolved matches | ${report.summary.open_issues} |`));
assert.ok(text.includes(`project version ${report.project_version}`));
await writeFile(`${out}/report.md`, text);

const anonymous = await browser.newContext();
const intruder = await signedIn(state.intruder);
const access = {
  anonymous_markdown: (await anonymous.request.get(`${api}/report.md`)).status(),
  anonymous_pdf: (await anonymous.request.post(`${api}/report.pdf`)).status(),
  other_account_report: (await intruder.context.request.get(api)).status(),
  other_account_markdown: (await intruder.context.request.get(`${api}/report.md`)).status(),
  other_account_pdf: (await intruder.context.request.post(`${api}/report.pdf`)).status(),
};
console.log(JSON.stringify({ access }));
assert.deepEqual(access, { anonymous_markdown: 401, anonymous_pdf: 401, other_account_report: 404, other_account_markdown: 404, other_account_pdf: 404 });

if (flags.has("--pdf")) {
  const [[response, download], ms] = await timed(() => Promise.all([
    page.waitForResponse(row => row.url().endsWith("/originality/report.pdf"), { timeout: 120000 }),
    page.waitForEvent("download", { timeout: 120000 }),
    page.getByRole("button", { name: "Download report (PDF)", exact: true }).click(),
  ]));
  assert.equal(response.status(), 200);
  assert.equal(response.headers()["content-type"], "application/pdf");
  assert.equal(response.headers()["cache-control"], "private, no-store");
  assert.match(download.suggestedFilename(), /^plagiarism-report-[a-z0-9-]+\.pdf$/);
  await download.saveAs(`${out}/report.pdf`);
  assert.equal((await readFile(`${out}/report.pdf`)).subarray(0, 5).toString(), "%PDF-");
  const pair = await Promise.all([0, 1].map(() => timed(() => context.request.post(`${api}/report.pdf`, { timeout: 120000 }))));
  const timings = [];
  for (const [index, [reply, took]] of pair.entries()) {
    assert.equal(reply.status(), 200, `simultaneous download ${index + 1}`);
    await writeFile(`${out}/simultaneous-${index + 1}.pdf`, await reply.body());
    timings.push(took);
  }
  console.log(JSON.stringify({ browser_pdf_ms: ms, simultaneous_ms: timings }));
}

await browser.close();
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
console.log("Originality downloads checked in the browser");
