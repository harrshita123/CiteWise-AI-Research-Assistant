// Real-browser walkthrough of Research Studio against an isolated local API (no fixtures, no mocked responses).
//
// Local testing only. Requires Playwright installed locally without saving it to package.json
// (`npm install --no-save playwright`) and Google Chrome. Start the isolated API (backend/scripts/run_isolated_studio.py)
// and the dev server with `CITEWISE_API_PROXY=http://127.0.0.1:8010 npx vite --port 5180`, then:
//
//   node scripts/browser_studio_e2e.mjs --email e2e@example.com --project <id> --out /path/to/screenshots [--generate]
//
// Checks: sign-in, Dashboard, Library and Research Q&A pages load; the Studio entry page; an existing project's
// Research, Write and Review stages in both themes; the editor holds no raw citation markers; an author edit
// survives a page reload; a suggested table can be included; DOCX export downloads; and, with --generate,
// "Write remaining sections" can be cancelled and resumed from the browser.
import { chromium } from "playwright";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) =>
  value.startsWith("--") ? [...pairs, [value.slice(2), all[index + 1]?.startsWith("--") || all[index + 1] === undefined ? true : all[index + 1]]] : pairs, []));
const base = args.base ?? "http://localhost:5180";
const out = args.out;
mkdirSync(out, { recursive: true });
const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok: Boolean(ok), detail }); console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`); };

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, acceptDownloads: true });
const page = await context.newPage();
const shot = async (name) => page.screenshot({ path: join(out, `${name}.png`), fullPage: false });
const errors = [];
page.on("pageerror", error => errors.push(String(error)));

try {
  await page.goto(`${base}/login`);
  await page.fill("#login-email, input[name=email]", args.email);
  await page.fill("#login-password, input[name=password]", args.password ?? "local-e2e-password");
  await Promise.all([page.waitForURL(url => !url.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
  check("sign in with email and password", true, page.url());

  for (const [path, name] of [["/home", "dashboard"], ["/papers", "library"], ["/research", "research-qa"], ["/studio", "studio-entry"]]) {
    await page.goto(base + path);
    await page.waitForLoadState("networkidle");
    await shot(name);
    check(`${name} page renders`, (await page.locator("main, #root").first().innerText()).trim().length > 20);
  }

  await page.goto(`${base}/studio?project=${args.project}`);
  // Studio polls for run status, so wait for elements rather than network idle.
  await page.getByRole("button", { name: "Research", exact: true }).click();
  await page.getByRole("region", { name: "Evidence" }).waitFor({ timeout: 30000 }).catch(() => undefined);
  await page.waitForTimeout(1500);
  await shot("research-stage");
  check("research stage shows the evidence panel", await page.getByRole("region", { name: "Evidence" }).count() > 0);

  await page.getByRole("button", { name: "Write", exact: true }).click();
  const editor = page.locator(".studio-manuscript-text");
  await editor.first().waitFor({ timeout: 20000 });
  await shot("write-stage-dark");
  const bodies = await editor.evaluateAll(nodes => nodes.map(node => node.value));
  const titles = await page.locator(".studio-document-section h2").allInnerTexts();
  const body = bodies.filter((_, index) => !/^(references|bibliography)$/i.test(titles[index] ?? "")).join("\n");
  check("editor text has no citation chips, source IDs or DOI markers", !/\[@source-|\bdoi\.org\b|\[\d+\]/.test(body),
    `${body.split(/\s+/).filter(Boolean).length} words in body sections`);

  const generate = page.getByRole("button", { name: /Write remaining sections|Generate Full Manuscript/ });
  if (args.generate && await generate.isEnabled()) {
    await generate.click();
    await page.getByRole("button", { name: "Cancel" }).waitFor({ timeout: 30000 });
    await page.waitForTimeout(4000);
    await shot("generation-running");
    await page.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Resume" }).waitFor({ timeout: 180000 });
    await shot("generation-cancelled");
    check("generation can be cancelled from the browser", true);
    await page.getByRole("button", { name: "Resume" }).click();
    await page.getByRole("button", { name: "Cancel" }).waitFor({ timeout: 30000 });
    await shot("generation-resumed");
    check("cancelled generation resumes from the browser", true);
    await page.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Resume" }).waitFor({ timeout: 180000 });
  }

  // Author edit, then a full reload: the text must come back from the server copy.
  const target = editor.first();
  const marker = ` Author edit ${Date.now()}.`;
  await target.click();
  await target.press("End");
  await target.type(marker);
  await page.waitForTimeout(3500);
  await page.reload();
  await page.locator(".studio-manuscript-text").first().waitFor({ timeout: 20000 });
  const reloaded = await page.locator(".studio-manuscript-text").first().inputValue();
  check("author edit survives a page reload", reloaded.includes(marker.trim()));
  // Leave the project as it was.
  await page.locator(".studio-manuscript-text").first().fill(reloaded.replace(marker, ""));
  await page.waitForTimeout(3500);

  await page.getByRole("button", { name: "Review & Export", exact: true }).click();
  await page.getByRole("button", { name: /Word|DOCX/i }).first().waitFor({ timeout: 30000 });
  await page.waitForTimeout(2500);
  await shot("review-stage");
  const include = page.getByRole("button", { name: "Include table" });
  if (await include.count()) {
    await include.first().click();
    await page.waitForTimeout(1500);
    await page.getByRole("region", { name: "Suggested figures and tables" }).screenshot({ path: join(out, "suggested-table.png") });
    check("suggested comparison table can be included", await page.getByText("Included in exports after the comparative section.").count() > 0);
  } else {
    check("suggested comparison table offered", false, "no table suggestion (needs two studies with extracted details)");
  }
  // A final export is refused while cited references have unverified metadata; the blocker names them and offers a draft.
  await page.getByRole("button", { name: /Word|DOCX/i }).first().click();
  const blocker = page.getByRole("alert", { name: "References needing verification" });
  const downloadStarted = page.waitForEvent("download", { timeout: 60000 });
  await Promise.race([downloadStarted.catch(() => undefined), blocker.waitFor({ timeout: 60000 }).catch(() => undefined)]);
  if (await blocker.count()) {
    await blocker.screenshot({ path: join(out, "export-blocked-references.png") });
    check("export names references with unverified metadata", (await blocker.locator("li").count()) > 0,
      `${await blocker.locator("li").count()} references listed`);
    await blocker.getByRole("button", { name: "Export as draft with these marked" }).click();
  }
  const download = await downloadStarted;
  const saved = join(out, download.suggestedFilename());
  await download.saveAs(saved);
  check("DOCX export downloads from the browser", download.suggestedFilename().endsWith(".docx"), saved);
  await shot("after-export");

  await page.evaluate(() => { localStorage.setItem("citewise-theme", "light"); document.documentElement.dataset.theme = "light"; });
  await page.reload();
  await page.getByRole("button", { name: /Word|DOCX/i }).first().waitFor({ timeout: 30000 });
  await page.waitForTimeout(1500);
  await shot("review-stage-light");
  await page.getByRole("button", { name: "Write", exact: true }).click();
  await page.locator(".studio-manuscript-text").first().waitFor({ timeout: 20000 });
  await shot("write-stage-light");
  check("light theme renders", (await page.evaluate(() => document.documentElement.dataset.theme)) === "light");
  await page.evaluate(() => localStorage.setItem("citewise-theme", "dark"));
} catch (error) {
  check("walkthrough completed without an exception", false, String(error).slice(0, 300));
  await shot("failure").catch(() => undefined);
} finally {
  check("no uncaught page errors", !errors.length, errors.slice(0, 3).join(" | "));
  writeFileSync(join(out, "results.json"), JSON.stringify(results, null, 1));
  await browser.close();
}
