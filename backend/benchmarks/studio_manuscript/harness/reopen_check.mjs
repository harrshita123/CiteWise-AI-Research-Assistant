// Reopen completed projects in a fresh browser session and visit every stage; the caller counts model calls and jobs
// in the API log before and after. Usage: node reopen_check.mjs <base> <email> <project> [<project> ...]
import { chromium } from "../../../../frontend/node_modules/playwright/index.mjs";
const [base, email, ...projects] = process.argv.slice(2);
const browser = await chromium.launch({ channel: "chrome", headless: true });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
await page.goto(`${base}/login`); await page.fill("#login-email, input[name=email]", email); await page.fill("#login-password, input[name=password]", "local-e2e-password");
await Promise.all([page.waitForURL(u => !u.pathname.startsWith("/login")), page.click("button[type=submit]")]);
for (const project of projects) {
  await page.goto(`${base}/studio?project=${project}`); await page.waitForTimeout(4000);
  for (const stage of ["Understand", "Research", "Write", "Review & Export"]) {
    const tab = page.getByRole("button", { name: stage, exact: true });
    if (await tab.count()) { await tab.click(); await page.waitForTimeout(3500); }
  }
  const text = await page.locator("body").innerText();
  console.log(JSON.stringify({ project, coverage: (text.match(/EVIDENCE COVERAGE\s+\S+/) || [""])[0], completeness: (text.match(/COMPLETENESS\s+[^\n]+/) || [""])[0].slice(0, 60),
    preparing: /Retrieving|Preparing|Analyzing|Writing manuscript/.test(text) }));
}
await browser.close();
