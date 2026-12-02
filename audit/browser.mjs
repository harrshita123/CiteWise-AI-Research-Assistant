import assert from "node:assert/strict";
import { mkdirSync, writeFileSync, existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(new URL("../frontend/package.json", import.meta.url));
const { chromium } = require("playwright");
const root = fileURLToPath(new URL("../frontend/dist", import.meta.url));
const out = process.argv[2] || "audit/artifacts/browser";
const origin = "https://audit.example";
mkdirSync(out, { recursive: true });
const results = [];
const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ viewport: { width: 1400, height: 920 } });
let signedIn = true, expireOnSummary = false;
const logs = [];
const projects = new Map();
const paper = { id: "fixture-paper", filename: "Synthetic coastal observations.pdf", status: "ready",
  page_count: 3, chunk_count: 8, embedding_model: "fixture", embedding_dimensions: 384,
  created_at: "2026-10-01T00:00:00Z", error: null };
const uploadedPaper = { ...paper, id: "fixture-upload", filename: "New coastal analysis.pdf" };
let library = [paper];
const user = { id: "fixture-user", email: "audit@example.com", name: "Audit Researcher", role: "user" };
const json = (route, body, status = 200) => route.fulfill({ status, json: body });
const missing = new Set();
await context.route("**/*", route => {
  const request = route.request(), url = new URL(request.url()), path = url.pathname;
  if (url.origin !== origin) return route.abort();
  if (!path.startsWith("/api/")) {
    const asset = join(root, path);
    return route.fulfill({ path: path.startsWith("/assets/") && existsSync(asset) ? asset : join(root, "index.html") });
  }
  const method = request.method();
  logs.push(method + " " + path + url.search);
  if (path.endsWith("/auth/demo")) return json(route, { demo_mode: false });
  if (path.endsWith("/auth/me")) return signedIn ? json(route, user) : json(route, { detail: "Sign in is required." }, 401);
  if (path.endsWith("/auth/logout")) { signedIn = false; return route.fulfill({ status: 204 }); }
  if (path.endsWith("/papers/summary")) {
    if (expireOnSummary) { signedIn = false; return json(route, { detail: "Session expired." }, 401); }
    return json(route, { total: 1, ready: 1, processing: 0, failed: 0 });
  }
  if (path.endsWith("/papers") && method === "POST") {
    library = [uploadedPaper, ...library];
    return json(route, { paper: uploadedPaper, chunks: [] }, 201);
  }
  if (path.endsWith("/papers")) return json(route, library);
  const selected = library.find(item => path.endsWith("/papers/" + item.id));
  if (selected && method === "DELETE") {
    library = library.filter(item => item.id !== selected.id);
    return route.fulfill({ status: 204 });
  }
  if (selected) return json(route, { paper: selected, chunks: [] });
  if (path.endsWith("/research/capabilities")) return json(route, { answer_generation: false, retry_after_seconds: 0 });
  if (path.endsWith("/recommendations")) return json(route, { status: "insufficient_evidence", recommendations: [] });
  if (path.endsWith("/research/conversations")) return json(route, []);
  if (path.endsWith("/studio/projects")) return json(route, [...projects.values()]);
  if (path.endsWith("/discovery/studio")) return json(route, { results: [], provider_errors: {}, page: 1, has_more: false });
  if (path.endsWith("/understand")) return json(route, { plan: { domain: "Coastal science", problem: "Compare controls",
    objectives: "Review available observations", researchQuestions: "How do the samples compare?", paperType: "Review",
    direction: "Narrative review", scope: "Public studies", keywords: ["coastal samples"] }, model_dispatch_count: 0 });
  if (path.endsWith("/orchestra/capabilities")) return json(route, { pdf_export: false });
  if (path.endsWith("/orchestra/runs")) return json(route, []);
  if (path.endsWith("/visual-suggestions")) return json(route, { figures: [], tables: [] });
  const project = path.match(/\/studio\/projects\/([\w-]+)(\/save)?$/);
  if (project?.[2] && method === "POST") {
    const body = request.postDataJSON();
    const version = body.version + 1;
    projects.set(project[1], { version, project: body.project });
    return json(route, { version });
  }
  if (project && projects.has(project[1])) return json(route, projects.get(project[1]));
  missing.add(method + " " + path.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, "[fixture-id]"));
  return json(route, { detail: "Unstubbed audit endpoint." }, 404);
});
const page = await context.newPage();
page.setDefaultTimeout(4000);
const errors = [];
page.on("pageerror", error => errors.push(error.name));
const go = (path) => page.goto(origin + path);
const snap = (name) => page.screenshot({ path: join(out, name + ".png") });
async function check(name, run) {
  try { await run(); results.push({ name, passed: true }); }
  catch (e) { results.push({ name, passed: false, reason: e.message.split("\n")[0] }); }
}
try {
  await check("Protected route redirects unauthenticated visitor", async () => {
    signedIn = false;
    await go("/papers");
    await page.waitForURL("**/login");
  });
  signedIn = true;
  await check("Dashboard renders fixture count and latest paper", async () => {
    await go("/home");
    await page.getByRole("heading", { name: paper.filename }).waitFor();
    assert.deepEqual(await page.getByRole("region", { name: "Paper overview" }).locator("strong").allInnerTexts(), ["1", "1", "0"]);
    await snap("dashboard");
  });
  await check("Library document opens and persists after refresh", async () => {
    await go("/papers?paper=" + paper.id);
    await page.getByRole("heading", { name: paper.filename }).waitFor();
    await page.reload();
    await page.getByRole("heading", { name: paper.filename }).waitFor();
  });
  await check("Research Q&A direct link opens without launching inference", async () => {
    const start = logs.length;
    await go("/research?paper=" + paper.id);
    await page.getByRole("heading", { name: "Ask your paper" }).waitFor();
    assert.equal(logs.slice(start).filter(line => line.startsWith("POST ")).length, 0);
    const count = logs.slice(start).filter(line => line.includes("limit=100&offset=0&status=ready")).length;
    results.push({ name: "Measured fresh Research route ready-paper fetch count", count });
    assert.equal(count, 1);
  });
  await check("Library upload, delete and manual refresh update the ready-paper sidebar", async () => {
    await page.getByRole("link", { name: "Library", exact: true }).click();
    const sidebar = page.getByRole("region", { name: "PDF folders" });
    await page.locator("#paper-file").setInputFiles({
      name: uploadedPaper.filename, mimeType: "application/pdf", buffer: Buffer.from("%PDF- fixture"),
    });
    await page.getByRole("button", { name: "Upload and prepare" }).click();
    const uploaded = sidebar.getByRole("button", { name: new RegExp(uploadedPaper.filename) });
    await uploaded.waitFor();
    page.once("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "Delete " + uploadedPaper.filename, exact: true }).click();
    await uploaded.waitFor({ state: "detached" });
    const updatedName = "Updated coastal observations.pdf";
    library = [{ ...paper, filename: updatedName }];
    await page.getByRole("button", { name: "Refresh list" }).click();
    await sidebar.getByRole("button", { name: new RegExp(updatedName) }).waitFor();
    await page.getByRole("link", { name: "Research", exact: true }).click();
    await page.getByRole("heading", { name: "Ask your paper" }).waitFor();
    assert.equal(await page.locator("select option").filter({ hasText: uploadedPaper.filename }).count(), 0);
  });
  await check("Start New Research can be entered by keyboard", async () => {
    await go("/studio");
    const button = page.getByRole("button", { name: "Start New Research", exact: true });
    await button.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("navigation", { name: "Research workflow" }).waitFor();
    assert.equal(await page.locator('[aria-current="step"]').innerText(), "Understand");
    assert.equal(await page.getByRole("button", { name: "Write", exact: true }).isDisabled(), true);
    await snap("new-understand");
  });
  await check("Research preparation shows evidence limits and collapsed plan", async () => {
    await page.getByLabel("Research idea").fill("Compare independent coastal water sample observations");
    await page.getByRole("button", { name: "Analyze topic and find studies" }).click();
    await page.getByRole("list", { name: "Research progress" }).waitFor();
    await page.getByText(/No publications matched the current plan/).waitFor();
    assert.equal(await page.getByRole("button", { name: "Approve direction and open manuscript" }).isDisabled(), true);
    assert.equal(await page.getByText("Edit research plan", { exact: true }).evaluate(node => node.parentElement.open), false);
    await snap("research-empty");
  });
  await check("Build on Existing Research exposes Library and Upload after mobile layout", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await go("/studio");
    await page.getByRole("button", { name: "Build on Existing Research", exact: true }).click();
    await page.getByRole("button", { name: "Choose from Library" }).waitFor();
    await page.getByRole("button", { name: "Upload PDF", exact: true }).click();
    assert.equal(await page.getByRole("button", { name: "Upload PDF", exact: true }).getAttribute("aria-pressed"), "true");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    await snap("similar-mobile");
  });
  await check("Theme toggle persists after refresh", async () => {
    await page.setViewportSize({ width: 1400, height: 920 });
    await go("/studio");
    await page.getByRole("heading", { name: "Research Studio" }).waitFor();
    const light = page.getByRole("button", { name: "Switch to light theme" });
    if (await light.count()) await light.click();
    await page.getByRole("button", { name: "Switch to dark theme" }).waitFor();
    await snap("studio-light");
    await page.getByRole("button", { name: "Switch to dark theme" }).click();
    await page.getByRole("button", { name: "Switch to light theme" }).waitFor();
    await page.reload();
    await page.getByRole("button", { name: "Switch to light theme" }).waitFor();
    await snap("studio-dark");
  });
  await check("Saved manuscript supports section navigation, review and a marked Markdown download", async () => {
    await go("/studio");
    await page.getByRole("button", { name: "Start New Research", exact: true }).click();
    const id = new URL(page.url()).searchParams.get("project");
    await page.waitForResponse(reply => reply.url().endsWith("/" + id + "/save") && reply.ok());
    const saved = projects.get(id);
    const sentence = "Synthetic coastal samples contained elevated nitrate.";
    const unchecked = "Sediment salinity was lower in the control area.";
    Object.assign(saved.project, {
      title: "Coastal audit fixture", topic: "Coastal audit fixture", stage: "Write", editor: true,
      updated: new Date(Date.now() + 1000).toISOString(),
      sections: [{ id: "section-a", title: "Introduction", body: sentence + " " + unchecked }],
      current: "section-a", claims: [
        { id: "claim-a", sectionId: "section-a", text: sentence, status: "Supported", sourceId: "source-a", passageId: "p1" },
        { id: "claim-b", sectionId: "section-a", text: unchecked, status: "Not checked", sourceId: "source-a", passageId: "p2" },
      ],
      candidates: [{ id: "source-a", title: "Synthetic coastal source", authors: "Audit fixture", paperId: paper.id }],
      approved: ["source-a"],
      verification: { status: "incomplete", counts: { Supported: 1, "Not checked": 1 },
        removed: [{ sectionId: "section-a", text: "Removed fixture statement.", status: "Unsupported" }] },
    });
    await page.reload();
    await page.locator(".studio-manuscript-text").first().waitFor();
    await page.getByRole("button", { name: "Review & Export", exact: true }).click();
    const review = page.getByRole("region", { name: "Evidence review" });
    assert.match(await review.innerText(), /1 statements match their sources · 1 not yet checked · 1 removed/);
    assert.equal(await page.getByRole("button", { name: "PDF", exact: true }).count(), 0);
    await snap("review-draft");
    const pending = page.waitForEvent("download");
    await page.getByRole("button", { name: "Markdown", exact: true }).click();
    const download = await pending;
    const markdownPath = join(out, "fixture-draft.md");
    await download.saveAs(markdownPath);
    const markdown = readFileSync(markdownPath, "utf8");
    assert.match(markdown, /DRAFT/);
    assert.match(markdown, /## Introduction/);
    results.push({ name: "Markdown serializes clean claim mapping as citation", passed: /\[1\]/.test(markdown), coordination: true });
  });
  await check("Session expiry during Dashboard paper data loads sends user to sign-in", async () => {
    expireOnSummary = true;
    await go("/home");
    await page.waitForURL("**/login");
  });
  signedIn = true;
  expireOnSummary = false;
  await check("Sign out returns to the landing page and protects the workspace", async () => {
    await go("/home");
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.waitForURL(url => url.pathname === "/");
    await go("/home");
    await page.waitForURL("**/login");
  });
  await check("No uncaught browser errors", async () => assert.deepEqual(errors, []));
} finally {
  await browser.close();
  writeFileSync(join(out, "results.json"), JSON.stringify({ results, unstubbed: [...missing], requests: logs }, null, 2));
}
if (results.some(item => item.passed === false)) process.exitCode = 1;
