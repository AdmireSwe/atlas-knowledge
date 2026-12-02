/* Exercise only the npm-installed Chromium driver against the released web image. */
const { chromium, expect } = require("@playwright/test");
const { execFileSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const { readFileSync } = require("node:fs");
const path = require("node:path");

async function main() {
  const [origin, state, python, evidence] = process.argv.slice(2);
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
  });
  const token = readFileSync(path.join(state, "browser.token"), "utf8").trim();
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } });
    const first = await page.goto(origin);
    if (!first.ok()) throw new Error("The release web image did not serve the console.");
    await page.getByRole("button", { name: "Connect workspace", exact: true }).first().click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Access token").fill(token);
    await dialog.getByRole("button", {name: "Connect", exact: true}).click();
    await expect(dialog).toHaveCount(0);
    await page.getByRole("link", {name: "Documents", exact:true}).click();
    await expect(page.getByText("Read-only access",{exact:true})).toBeVisible();
    await page.getByRole("button",{name:"guide",exact:true}).click();
    const inspector = page.getByRole("dialog",{name:"Source inspector"});
    await expect(inspector.getByText("The museum reference desk closes at six.", {exact:true})).toBeVisible();
    await page.screenshot({path: path.join(evidence,"release-browser.png"),animations:"disabled"});
    execFileSync(python, ["-I","-m","atlas_knowledge.credentials","--policy",path.join(state,"config","access.json"),
      "revoke","--digest",createHash("sha256").update(token).digest("hex")], {stdio:"pipe"});
    const rejected = page.waitForResponse(r=>new URL(r.url()).pathname === "/api/v1/session" && r.status() === 401);
    await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
    await rejected;
    await expect(inspector).toHaveCount(0);
    await expect(page.getByText("The museum reference desk closes at six.", {exact:true})).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Connect workspace",exact:true}).first()).toBeVisible();
  } finally { await browser.close(); }
}

main().catch(e=>{ console.error(e.message); process.exitCode = 1; });
