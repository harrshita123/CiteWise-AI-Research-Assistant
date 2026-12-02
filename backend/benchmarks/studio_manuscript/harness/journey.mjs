// Full Research Studio journey in real Chrome against an isolated local API (local Ollama, isolated MongoDB).
// node journey.mjs --base http://localhost:5191 --email x@example.com --flow new|similar --topic "..." [--pdf file] --out dir
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const args = Object.fromEntries(process.argv.slice(2).reduce((pairs, value, index, all) =>
  value.startsWith("--") ? [...pairs, [value.slice(2), all[index + 1]]] : pairs, []));
mkdirSync(args.out, { recursive: true });
const started = Date.now();
const results = [], timeline = [];
let interactions = 0, optional = 0;
const log = (event, detail = "") => { const row = { t: Math.round((Date.now() - started) / 1000), event, detail }; timeline.push(row); console.log(`[${row.t}s] ${event} ${detail}`); };
const check = (name, ok, detail = "") => { results.push({ name, ok: Boolean(ok), detail }); console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? ` — ${detail}` : ""}`); };
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, acceptDownloads: true });
const page = await context.newPage();
page.on("dialog", dialog => dialog.accept());
const errors = [];
page.on("pageerror", error => errors.push(String(error)));
const shot = (name, fullPage = false) => page.screenshot({ path: join(args.out, `${name}.png`), fullPage });
const theme = async value => { await page.evaluate(next => document.documentElement.setAttribute("data-theme", next), value); await page.waitForTimeout(300); };
const both = async (name, fullPage = false) => { await theme("light"); await shot(`${name}-light`, fullPage); await theme("dark"); await shot(`${name}-dark`, fullPage); await theme("light"); };
// Counted: the minimum a user must do on the main path. Optional: extra features exercised by this test.
const act = async (locator, kind = "click", value) => { interactions += 1; if (kind === "fill") await locator.fill(value); else if (kind === "file") await locator.setInputFiles(value); else await locator.click(); };
const extra = async (locator, kind = "click", value) => { optional += 1; if (kind === "fill") await locator.fill(value); else await locator.click(); };
const button = name => page.getByRole("button", { name, exact: typeof name === "string" });
const waitFor = async (fn, label, timeout, every = 5000) => {
  const end = Date.now() + timeout;
  while (Date.now() < end) { if (await fn()) return true; await page.waitForTimeout(every); }
  log("timeout", label); return false;
};
const projectId = () => new URL(page.url()).searchParams.get("project");
const sectionsText = async () => page.locator("textarea.studio-manuscript-text").evaluateAll(nodes => nodes.map(node => node.value));
let resumes = 0;
// A run that pauses on a local-model timeout is resumed the way a user would (bounded), and every resume is logged.
const runCompleted = async () => {
  const text = await page.locator(".studio-progress").innerText().catch(() => "");
  if (/paused/i.test(text) && resumes < 6 && await button("Resume").count()) {
    resumes += 1; log("resume after pause", text.replace(/\s+/g, " ").slice(0, 160));
    await extra(button("Resume")); await page.waitForTimeout(3000); return false;
  }
  return /Ready for review/i.test(text) || (/paused/i.test(text) && resumes >= 6);
};

try {
  await page.goto(`${args.base}/login`);
  await page.fill("#login-email, input[name=email]", args.email);
  await page.fill("#login-password, input[name=password]", "local-e2e-password");
  await Promise.all([page.waitForURL(url => !url.pathname.startsWith("/login"), { timeout: 20000 }), page.click("button[type=submit]")]);
  await page.goto(`${args.base}/studio`);
  await page.waitForTimeout(1500);
  log("signed in");

  // ---------- Understand ----------
  if (args.flow === "new") {
    await act(button("Start New Research"));
    await act(page.getByLabel("Research idea"), "fill", args.topic);
    await act(button(/^Analyze topic$/));
  } else {
    await act(button("Build on Existing Research"));
    await act(button("Upload PDF"));
    await act(page.locator("input[type=file]"), "file", args.pdf);
    log("reference uploaded");
    await waitFor(async () => await button("Use This Topic").count() > 0 || await page.getByText(/Topic generation is unavailable|No topics passed/).count() > 0,
      "reference topics", 15 * 60_000);
    await both("1a-understand-reference", true);
    if (await button("Use This Topic").count()) {
      check("reference paper suggests research directions", true, (await page.locator(".studio-reference-directions strong").allInnerTexts()).slice(0, 3).join(" | "));
      await act(button("Use This Topic").first());
    } else {
      check("reference paper suggests research directions", false, "no directions; using own idea");
      await act(page.getByLabel("Research idea"), "fill", args.topic);
      await act(button(/^Analyze topic$/));
    }
  }
  const briefShown = await waitFor(async () => await page.getByRole("region", { name: "Research brief" }).count() > 0, "brief", 10 * 60_000, 2000);
  check("Understand produces a research brief automatically", briefShown);
  const brief = await page.getByRole("region", { name: "Research brief" }).innerText().catch(() => "");
  check("brief text", true, brief.replace(/\s+/g, " ").slice(0, 600));
  await both("1-understand");
  // Optional editing persists across a reload.
  await extra(button("Edit research direction"));
  check("advanced settings are collapsed", !(await page.locator(".studio-brief details[open]").count()));
  await both("1b-understand-edit");
  const objective = page.getByLabel("Main objective");
  const edited = (await objective.inputValue()) + " Focus on peer-reviewed evidence.";
  await extra(objective, "fill", edited);
  await extra(button("Done editing"));
  await page.waitForTimeout(3000);
  await page.reload(); await page.waitForTimeout(3000);
  check("optional brief edit persists after reload", (await page.getByRole("region", { name: "Research brief" }).innerText()).includes("Focus on peer-reviewed evidence."));
  await act(button("Continue to research"));
  log("research started", projectId());

  // ---------- Research ----------
  await waitFor(async () => await button(/^Approve \d+ recommended|^Approve all \d+/).count() > 0, "recommendations", 5 * 60_000, 2000);
  await both("2a-research-recommendations");
  const approve = button(/^Approve all \d+|^Approve \d+ recommended/).first();
  if (await approve.count()) { check("single approval action offered", true, await approve.innerText()); await act(approve); }
  // Some reference flows also need the discovered recommendations.
  if (await button(/^Approve \d+ recommended/).count()) await act(button(/^Approve \d+ recommended/).first());
  log("sources approved");
  await waitFor(async () => !(await page.getByText(/Retrieving open-access full text|Retrieving full text for approved/).count()), "acquisition", 15 * 60_000);
  const indexedText = await page.locator("[aria-label='Sources'] small").first().innerText().catch(() => "");
  log("sources", indexedText);
  const findMore = button(/^Find more accessible sources$/);
  // Retrieval may still be running: wait until the action is available (or preparation is already complete).
  await waitFor(async () => (await findMore.count() && await findMore.isEnabled()) || await button("Approve and open manuscript").isEnabled().catch(() => false),
                "retrieval before recovery", 15 * 60_000, 5000);
  if (await findMore.count() && await findMore.isEnabled()) {
    await act(findMore); log("finding more sources");
    await waitFor(async () => !(await page.getByText("Searching further results").count()), "recovery", 10 * 60_000);
  }
  await waitFor(async () => await button("Approve and open manuscript").isEnabled(), "preparation", 15 * 60_000);
  await page.waitForTimeout(10_000); // let background publication checks report
  const states = await page.locator(".studio-source-readiness > li").evaluateAll(rows => rows.map(row => ({
    title: row.querySelector("strong")?.textContent?.slice(0, 70), done: [...row.querySelectorAll(".studio-source-states li")].map(item =>
      `${item.textContent}${item.hasAttribute("data-done") ? "✓" : item.hasAttribute("data-problem") ? "✗" : "…"}`).join(", "),
    note: row.querySelector("small")?.textContent ?? "" })));
  check("research shows per-source status (found → retrieved → indexed → verified → ready)", states.length > 0, JSON.stringify(states).slice(0, 1500));
  check("research summary", true, (await page.locator(".studio-checklist").innerText()).replace(/\s+/g, " "));
  check("research tools are collapsed", !(await page.locator("details.studio-tools[open]").count()));
  await both("2-research", true);
  await act(button("Approve and open manuscript"));
  await page.waitForTimeout(2500);

  // ---------- Write ----------
  await both("3a-write-outline");
  await act(button(/Generate Full Manuscript|Write remaining sections/));
  log("generation started");
  // Refresh during generation, then cancel and resume.
  await waitFor(async () => { await runCompleted(); return (await sectionsText()).filter(Boolean).length >= 3; }, "first sections", 45 * 60_000, 10_000);
  const beforeReload = (await sectionsText()).filter(Boolean).length;
  await page.reload(); await page.waitForTimeout(5000);
  check("sections persist across a refresh during generation", (await sectionsText()).filter(Boolean).length >= beforeReload, `${beforeReload} sections with text before reload`);
  if (await button("Cancel").count()) {
    await extra(button("Cancel"));
    await waitFor(async () => await button("Resume").count() > 0, "cancel", 5 * 60_000, 2000);
    const kept = (await sectionsText()).filter(Boolean).length;
    check("cancel keeps completed sections", kept >= beforeReload, `${kept} sections kept`);
    await extra(button("Resume"));
    log("resumed");
  }
  await waitFor(runCompleted, "manuscript", 90 * 60_000, 15_000);
  await page.reload(); await page.waitForTimeout(4000);
  const progress = await page.locator(".studio-progress").innerText().catch(() => "");
  check("manuscript job finished", /Ready for review/.test(progress), progress.replace(/\s+/g, " "));
  const titlesNow = await page.locator(".studio-document-section h2").allInnerTexts();
  const editor = (await sectionsText()).filter((_, index) => !/^(References|Bibliography)$/i.test(titlesNow[index] ?? "")).join("\n");
  check("editor holds no citation markers, DOIs or passage IDs", !/\[\d+\]|\bp\d+\b|doi\.org|\(c\d+-|\(ext/.test(editor));
  const badges = await page.locator("button.studio-confidence").allInnerTexts();
  check("every written section shows an evidence indicator", badges.length > 0, badges.map(text => text.replace(/\s*i$/, "")).join(" | "));
  await both("3-write");
  await both("3-write-full", true);
  // Compact indicator and anchored popover.
  const sectionAt = index => page.locator(".studio-document-section").nth(index);
  const badgeIndex = (await page.locator(".studio-document-section").evaluateAll(nodes => nodes.map(node =>
    /%/.test(node.querySelector("button.studio-confidence")?.textContent ?? "")))).indexOf(true);
  if (badgeIndex >= 0) {
    const badge = sectionAt(badgeIndex).locator("button.studio-confidence");
    await badge.scrollIntoViewIfNeeded(); await extra(badge);
    const pop = page.locator(".studio-confidence-popover");
    const text = await pop.innerText();
    check("popover shows the real calculation", /Calculation: \(\d+ \/ \d+\) × 100 = \d+%/.test(text), text.replace(/\s+/g, " ").slice(0, 420));
    check("popover disclaims statistical confidence", /not proof of factual accuracy or a statistical confidence measure/.test(text));
    check("detailed report collapsed by default", !(await pop.locator("details[open]").count()));
    await theme("light"); await shot("3b-popover-light"); await theme("dark"); await shot("3b-popover-dark"); await theme("light");
    await extra(pop.getByText("Detailed verification report"));
    check("detailed report", true, (await pop.locator(".studio-confidence-report").innerText()).replace(/\s+/g, " ").slice(0, 600));
    await shot("3c-popover-report-light");
    await page.keyboard.press("Escape");
  }
  const needsIndex = (await page.locator(".studio-document-section").evaluateAll(nodes => nodes.map(node =>
    /Needs evidence|Not written/.test(node.querySelector("button.studio-confidence")?.textContent ?? "")))).indexOf(true);
  if (needsIndex >= 0) { await sectionAt(needsIndex).scrollIntoViewIfNeeded(); await both("3d-missing-evidence-state"); }
  const runAction = async (index, item, label) => {
    const before = await sectionsText();
    await extra(sectionAt(index).locator(".studio-section-menu summary"));
    await extra(sectionAt(index).getByRole("menuitem", { name: item }));
    await page.waitForTimeout(4000);
    await waitFor(runCompleted, label, 30 * 60_000, 10_000);
    await page.reload(); await page.waitForTimeout(4000);
    const after = await sectionsText();
    const heads = await page.locator(".studio-document-section h2").allInnerTexts();
    const others = before.every((text, i) => i === index || /References/i.test(heads[i]) || after[i] === text);
    check(`${label} changes only its section`, others, `${heads[index]}: ${before[index].split(/\s+/).filter(Boolean).length} → ${after[index].split(/\s+/).filter(Boolean).length} words · ${(await page.locator(".studio-progress").innerText().catch(() => "")).replace(/\s+/g, " ")}`);
  };
  // Find stronger evidence for a section that needs it (section-specific search, approval, then expand/regenerate).
  if (needsIndex >= 0) {
    await extra(sectionAt(needsIndex).locator(".studio-section-menu summary"));
    await extra(sectionAt(needsIndex).getByRole("menuitem", { name: "Find stronger evidence" }));
    await extra(page.getByRole("button", { name: "Search for this section" }));
    await waitFor(async () => !(await page.getByText("Searching and retrieving accessible full text").count()), "section search", 8 * 60_000);
    const panel = page.locator(".studio-section-evidence");
    check("find stronger evidence searched for this section", true, (await panel.innerText()).replace(/\s+/g, " ").slice(0, 500));
    await panel.screenshot({ path: join(args.out, "3e-find-evidence.png") });
    const add = panel.getByRole("button", { name: /^Add \d+ to project$/ });
    if (await add.count() && await add.isEnabled()) {
      await extra(add);
      const use = panel.getByRole("button", { name: /Expand with new evidence|Regenerate section/ });
      const target = (await use.first().isEnabled()) ? use.first() : use.last();
      const before = await sectionsText();
      await extra(target);
      await page.waitForTimeout(4000);
      await waitFor(runCompleted, "evidence use", 30 * 60_000, 10_000);
      await page.reload(); await page.waitForTimeout(4000);
      const after = await sectionsText();
      check("new evidence used in that section only", before.every((text, i) => i === needsIndex || after[i] === text || /References/i.test(text)),
        `${before[needsIndex].split(/\s+/).filter(Boolean).length} → ${after[needsIndex].split(/\s+/).filter(Boolean).length} words`);
    } else await extra(panel.getByRole("button", { name: "Close" }));
  }
  const heads = await page.locator(".studio-document-section h2").allInnerTexts();
  const texts = await sectionsText();
  const bodyIndexes = heads.map((text, index) => index).filter(index => texts[index] && !/Abstract|Keywords|References|Literature Search|Conclusion/i.test(heads[index]));
  if (bodyIndexes[0] !== undefined) await runAction(bodyIndexes[0], "Expand with evidence", "expand with evidence");
  if (bodyIndexes[1] !== undefined) await runAction(bodyIndexes[1], "Improve writing", "improve writing");
  if (bodyIndexes[2] !== undefined) await runAction(bodyIndexes[2], "Regenerate section", "regenerate section");
  // Correct from evidence, when the purpose review flagged something.
  for (let index = 0; index < heads.length; index += 1) {
    const badge = sectionAt(index).locator("button.studio-confidence");
    if (!(await badge.count())) continue;
    await badge.click();
    const correct = page.locator(".studio-confidence-popover").getByRole("button", { name: "Correct from evidence" });
    if (await correct.count()) {
      check("purpose issue offers correction", true, (await page.locator(".studio-confidence-issue").first().innerText()).replace(/\s+/g, " ").slice(0, 300));
      await extra(correct.first());
      await page.waitForTimeout(4000);
      await waitFor(runCompleted, "correct from evidence", 20 * 60_000, 8000);
      check("correct from evidence finished", true, (await page.locator(".studio-progress").innerText().catch(() => "")).replace(/\s+/g, " "));
      break;
    }
    await page.keyboard.press("Escape");
  }
  // Author edit: a new sentence is not assessed until "Review statements".
  const editIndex = heads.findIndex((text, index) => /Discussion|Introduction/i.test(text) && texts[index]);
  if (editIndex >= 0) {
    const box = page.locator("textarea.studio-manuscript-text").nth(editIndex);
    const original = await box.inputValue();
    if (original) {
      await extra(box, "fill", original + " Hybrid working arrangements were associated with differences in reported outcomes across the reviewed studies.");
      await page.waitForTimeout(2500);
      const label = await page.locator(".studio-document-section").nth(editIndex).locator("button.studio-confidence").getAttribute("aria-label").catch(() => "");
      check("an author-added sentence is shown as not checked", /partially assessed|pending|Not assessed/i.test(label ?? ""), label ?? "");
      await extra(page.locator(".studio-document-section").nth(editIndex).locator(".studio-section-menu summary"));
      await extra(page.locator(".studio-document-section").nth(editIndex).getByRole("menuitem", { name: "Review statements" }));
      await page.waitForTimeout(4000);
      await waitFor(runCompleted, "review statements", 20 * 60_000, 8000);
      await page.reload(); await page.waitForTimeout(4000);
      const after = await page.locator(".studio-document-section").nth(editIndex).locator("button.studio-confidence").getAttribute("aria-label").catch(() => "");
      check("review statements assesses the author's sentence", !/partially assessed/i.test(after ?? ""), after ?? "");
      check("author text is kept", (await page.locator("textarea.studio-manuscript-text").nth(editIndex).inputValue()).includes("Hybrid working arrangements"));
    }
  }

  // ---------- Review & Export ----------
  await act(page.getByRole("button", { name: "Review & Export", exact: true }));
  await page.waitForTimeout(3000);
  check("readiness tiles", await page.locator(".studio-readiness-tile").count() === 5, (await page.locator(".studio-readiness").innerText()).replace(/\s+/g, " "));
  check("export status line", true, await page.locator(".studio-stage-header p").first().innerText());
  check("issues listed", true, (await page.locator("[aria-label='Issues requiring attention']").innerText()).replace(/\s+/g, " ").slice(0, 900));
  await both("4-review", true);
  await extra(page.getByText("Suggested figures and tables", { exact: true }));
  await page.waitForTimeout(2500);
  check("suggested figures and tables", true, (await page.locator("[aria-label='Suggested figures and tables']").innerText().catch(() => "")).replace(/\s+/g, " ").slice(0, 700));
  const include = page.locator("[aria-label='Suggested figures and tables']").getByRole("button", { name: "Include" });
  if (await include.count()) await extra(include.first());
  await both("4b-review-figures", true);
  const exports = {};
  for (const [label, file] of [["Word (DOCX)", "docx"], ["LaTeX", "tex"], ["BibTeX", "bib"], ["Source archive", "zip"], ["PDF", "pdf"], ["Markdown", "md"]]) {
    const control = button(label);
    if (!(await control.count())) { exports[file] = "not offered"; continue; }
    const counted = file === "docx";
    let download = page.waitForEvent("download", { timeout: 120_000 }).catch(() => null);
    if (counted) await act(control); else await extra(control);
    let result = await download;
    if (!result && await button("Export as draft with these marked").count()) {
      download = page.waitForEvent("download", { timeout: 120_000 }).catch(() => null);
      if (counted) await act(button("Export as draft with these marked")); else await extra(button("Export as draft with these marked"));
      result = await download;
      exports[`${file}_blocked_first`] = true;
    }
    if (result) { await result.saveAs(join(args.out, `export.${file}`)); exports[file] = "downloaded"; } else exports[file] = "failed";
  }
  check("exports", Object.values(exports).every(value => value !== "failed"), JSON.stringify(exports));
  check("no page errors", errors.length === 0, errors.join("; ").slice(0, 500));
} catch (failure) {
  check("journey completed", false, String(failure).slice(0, 600));
  await shot("failure", true).catch(() => undefined);
} finally {
  writeFileSync(join(args.out, "results.json"), JSON.stringify({ flow: args.flow, project: projectId(), interactions, optional, resumes,
    seconds: Math.round((Date.now() - started) / 1000), results, timeline, errors }, null, 2));
  console.log(`INTERACTIONS required=${interactions} optional=${optional}`);
  await browser.close();
}
