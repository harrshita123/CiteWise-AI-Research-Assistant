// Reopen completed work in a fresh browser session: every Studio stage, a page refresh and a second pass over the
// tabs, then the Library and a Research paper (starter questions), refreshed too. The caller counts work events in the
// API log. Usage: node persistence_check.mjs <base> <email> <paperId> <project> [<project> ...]
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
const [base, email, paper, ...projects] = process.argv.slice(2);
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
const requests = [];
page.on("request", request => { if (request.url().includes("/api/v1/") && request.method() !== "GET") requests.push(`${request.method()} ${new URL(request.url()).pathname}`); });
await page.goto(`${base}/login`); await page.fill("#login-email, input[name=email]", email); await page.fill("#login-password, input[name=password]", "local-e2e-password");
await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login")), page.click("button[type=submit]")]);
const stages = async () => {
  for (const stage of ["Understand", "Research", "Write", "Review & Export"]) {
    const tab = page.getByRole("button", { name: stage, exact: true });
    if (await tab.count()) { await tab.click(); await page.waitForTimeout(2500); }
  }
};
const results = [];
for (const project of projects) {
  await page.goto(`${base}/studio?project=${project}`); await page.waitForTimeout(4000);
  await stages(); await page.reload(); await page.waitForTimeout(4000); await stages();
  const text = await page.locator("body").innerText();
  results.push({ project, busy: /Retrieving|Preparing sources|Analyzing|Writing manuscript|Finding relevant research/.test(text) });
}
for (const path of ["/papers", `/research?paper=${paper}`]) {
  await page.goto(`${base}${path}`); await page.waitForTimeout(5000); await page.reload(); await page.waitForTimeout(5000);
}
const research = await page.locator("body").innerText();
console.log(JSON.stringify({ results, suggestions_shown: /Suggested|Try asking|questions/i.test(research), write_requests: requests }));
await browser.close();
