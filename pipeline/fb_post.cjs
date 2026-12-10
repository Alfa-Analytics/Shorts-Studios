// Posts ONE video to the owner's Facebook profile with the saved sign-in (OWNER 2026-12-10: "just a button which I
// click and the posting happens ... for yt and facebook (using the playwright)"). Only ever started by that click
// (pipeline/publish.post_facebook); never on a schedule, never several at once.
//
//   node fb_post.cjs <job.json>     job = {video, text, profile}
//
// Chrome opens with the owner's saved Facebook sign-in (C:/posting-automation/data/chrome-profile, used in place, never
// copied) and Chrome's sandbox ON. Steps (the ones that worked for the fine-tuning Reel on 2026-12-09): "What's on your
// mind" -> caption -> video -> wait until Facebook enables Post -> AI label ON (owner's choice, the video has an AI voice
// and script) -> Post -> find the new reel's link on the profile.
// stdout: {"step": ...} lines while it works, then ONE {"ok": true, "url": ...} or {"ok": false, "error": ...}.
// Facebook is not told the post is automated; Meta's terms don't allow that, the owner chose it knowing the risk.
const fs = require("fs");
const { chromium } = require("C:/posting-automation/node_modules/playwright-core");

const say = (o) => console.log(JSON.stringify(o));
const step = (s) => say({ step: s });

async function main() {
  const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  if (!fs.existsSync(job.video)) throw new Error("the video file is missing");
  step("opening Chrome with your Facebook sign-in");
  const ctx = await chromium.launchPersistentContext(job.profile, {
    channel: "chrome", headless: false, viewport: null, chromiumSandbox: true,
    ignoreDefaultArgs: ["--enable-automation"],
    args: ["--disable-blink-features=AutomationControlled", "--start-maximized"],
  });
  try {
    const page = ctx.pages()[0] || (await ctx.newPage());
    page.setDefaultTimeout(30000);
    await page.goto("https://www.facebook.com/", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(4000);
    if (/\/login|checkpoint/.test(page.url()) || !(await ctx.cookies("https://www.facebook.com")).some((c) => c.name === "c_user")) {
      throw new Error("Facebook is signed out in the posting Chrome: sign in there once, then try again");
    }

    step("starting a new post");
    await page.getByRole("button", { name: /what.s on your mind/i }).first().click();
    const dlg = page.locator('div[role="dialog"]').filter({ has: page.locator('[contenteditable="true"][role="textbox"]') }).last();
    await dlg.waitFor();
    await dlg.locator('[contenteditable="true"][role="textbox"]').first().click();
    await page.keyboard.insertText(job.text);

    step("adding the video");
    let input = dlg.locator('input[type="file"]').first();
    if (!(await input.count())) {
      await dlg.getByRole("button", { name: /photo\/video/i }).first().click();
      input = dlg.locator('input[type="file"]').first();
    }
    await input.waitFor({ state: "attached" });
    await input.setInputFiles(job.video);

    step("waiting for Facebook to take the video");
    const postBtn = () => page.getByRole("button", { name: /^post$/i });
    const enabled = async () => {
      const l = postBtn(); const n = await l.count();
      for (let i = 0; i < n; i++) {
        const b = l.nth(i);
        if ((await b.isVisible()) && (await b.getAttribute("aria-disabled")) !== "true") return b;
      }
      return null;
    };
    let post = null;
    for (let t = 0; t < 120 && !post; t++) { post = await enabled(); if (!post) await page.waitForTimeout(2500); }  // up to 5 minutes
    if (!post) throw new Error("Facebook never enabled the Post button (the video may still be uploading)");

    step("turning on the AI label");
    let sw = page.getByRole("switch", { name: /ai label/i }).first();
    if (!(await sw.isVisible().catch(() => false))) {
      const open = page.getByRole("button", { name: /ai label/i }).first();
      if (await open.isVisible().catch(() => false)) { await open.click(); await page.waitForTimeout(1200); }
      sw = page.getByRole("switch", { name: /ai label/i }).first();
    }
    if (!(await sw.isVisible().catch(() => false))) throw new Error("couldn't find Facebook's AI label switch, so nothing was posted");
    if ((await sw.getAttribute("aria-checked")) !== "true") { await sw.click(); await page.waitForTimeout(1200); }
    const gotIt = page.getByRole("button", { name: /^got it$/i }).first();
    if (await gotIt.isVisible().catch(() => false)) { await gotIt.click(); await page.waitForTimeout(800); }
    const back = page.getByRole("button", { name: /^(back|done|save)$/i }).first();
    if (!(await enabled()) && (await back.isVisible().catch(() => false))) { await back.click(); await page.waitForTimeout(1200); }
    if ((await sw.isVisible().catch(() => false)) && (await sw.getAttribute("aria-checked")) !== "true") {
      throw new Error("the AI label didn't switch on, so nothing was posted");
    }

    post = await enabled();
    if (!post) throw new Error("the Post button went away after the AI label: nothing was posted");
    step("posting");
    await post.click();
    // From here on it IS posted: whatever happens next, say ok (the app marks it posted, so it is never posted twice)
    let url = "", seen = false;
    try {
      for (let t = 0; t < 60 && (await dlg.isVisible().catch(() => false)); t++) await page.waitForTimeout(2000);  // the post box closes
      step("finding the new post's link");
      await page.waitForTimeout(8000);
      await page.goto("https://www.facebook.com/me", { waitUntil: "domcontentloaded" });
      await page.waitForTimeout(8000);
      const hrefs = await page.locator('a[href*="/reel/"], a[href*="/videos/"]').evaluateAll((as) => as.map((a) => a.href));
      if (hrefs.length) url = hrefs[0].split("?")[0];
      seen = await page.getByText(job.text.split(/\s+/).slice(0, 6).join(" "), { exact: false }).first().isVisible().catch(() => false);
    } catch (e) { /* posted; only the link is unknown */ }
    say({ ok: true, url: url || "https://www.facebook.com/me", seen });
  } finally {
    await ctx.close().catch(() => {});
  }
}

main().catch((e) => { say({ ok: false, error: String(e.message || e).split("\n")[0] }); process.exit(1); });
