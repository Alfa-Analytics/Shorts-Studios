// Posts ONE video to X (Twitter) with the owner's saved sign-in (OWNER 2026-12-10: "can we have a button for
// twitter/ as well"). Only ever started by that click (pipeline/publish.post_x); never on a schedule, never several at once.
//
//   node x_post.cjs <job.json>     job = {video, text, profile, dry}
//
// Chrome opens with the owner's saved X sign-in (C:/posting-automation/data/chrome-profile, used in place, never copied),
// Chrome's sandbox ON. Steps: compose box -> video -> caption -> wait until X enables Post (the video is processed) ->
// Post -> the new post's link (X's "Your post was sent" note, else the newest post on the profile).
// dry = everything except the Post click (a check that nothing is posted).
// stdout: {"step": ...} lines while it works, then ONE {"ok": true, "url": ...} or {"ok": false, "error": ...}.
// X is not told the post is automated; its terms don't allow that, the owner chose it knowing the risk.
const fs = require("fs");
const { chromium } = require("C:/posting-automation/node_modules/playwright-core");

const say = (o) => console.log(JSON.stringify(o));
const step = (s) => say({ step: s });

async function main() {
  const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  if (!fs.existsSync(job.video)) throw new Error("the video file is missing");
  if (!job.text) throw new Error("the X text is empty");
  step("opening Chrome with your X sign-in");
  const ctx = await chromium.launchPersistentContext(job.profile, {
    channel: "chrome", headless: false, viewport: null, chromiumSandbox: true,
    ignoreDefaultArgs: ["--enable-automation"],
    args: ["--disable-blink-features=AutomationControlled", "--start-maximized"],
  });
  try {
    const page = ctx.pages()[0] || (await ctx.newPage());
    page.setDefaultTimeout(30000);
    await page.goto("https://x.com/home", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(4000);
    if (/\/(login|i\/flow\/login|logout)/.test(page.url()) || !(await ctx.cookies("https://x.com")).some((c) => c.name === "auth_token")) {
      throw new Error("X is signed out in the posting Chrome: sign in there once, then try again");
    }
    const me = await page.locator('[data-testid="AppTabBar_Profile_Link"]').first().getAttribute("href").catch(() => null);

    step("starting a new post");
    await page.goto("https://x.com/compose/post", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(3000);
    const dlg = page.locator('[role="dialog"]').filter({ has: page.locator('[data-testid="tweetTextarea_0"]') }).last();
    await dlg.waitFor();

    step("adding the video");
    const input = dlg.locator('input[data-testid="fileInput"]').first();
    await input.waitFor({ state: "attached" });
    await input.setInputFiles(job.video);

    step("writing the caption");
    const editor = dlg.locator('[data-testid="tweetTextarea_0"]').first();
    await editor.click();
    await page.keyboard.insertText(job.text);

    step("waiting for X to take the video");
    const post = dlg.locator('[data-testid="tweetButton"]').first();
    await post.waitFor();
    let ok = false;
    for (let t = 0; t < 120 && !ok; t++) {  // up to 5 minutes: enabled once the video is uploaded and processed
      ok = (await post.getAttribute("aria-disabled")) !== "true" && !(await dlg.getByText(/uploading|processing/i).count());
      if (!ok) await page.waitForTimeout(2500);
    }
    if (!ok) throw new Error("X never enabled the Post button (the video may be too long or still processing)");
    if (job.dry) { say({ ok: true, dry: true, url: "" }); return; }

    step("posting");
    await post.click();
    // From here on it IS posted: whatever happens next, say ok (the app marks it posted, so it is never posted twice)
    let url = "";
    try {
      const toast = page.locator('[data-testid="toast"]').first();
      await toast.waitFor({ timeout: 60000 });
      const said = await toast.innerText();
      if (/(something went wrong|try again|limit|couldn.t)/i.test(said)) {
        say({ ok: false, error: "X said after Post: " + said.slice(0, 200), clicked: true });
        return;
      }
      const href = await toast.locator("a").first().getAttribute("href", { timeout: 5000 }).catch(() => null);
      if (href && /\/status\//.test(href)) url = new URL(href, "https://x.com").href;
      if (!url && me) {
        step("finding the new post's link");
        await page.waitForTimeout(5000);
        await page.goto("https://x.com" + me, { waitUntil: "domcontentloaded" });
        await page.waitForTimeout(6000);
        const hrefs = await page.locator('article a[href*="/status/"]').evaluateAll((as) => as.map((a) => a.href));
        if (hrefs.length) url = hrefs[0].split("?")[0].replace(/\/(photo|video|analytics).*$/, "");
      }
    } catch (e) { /* posted; only the link is unknown */ }
    say({ ok: true, url: url || (me ? "https://x.com" + me : "https://x.com/home") });
  } finally {
    await ctx.close().catch(() => {});
  }
}

main().catch((e) => { say({ ok: false, error: String(e.message || e).split("\n")[0] }); process.exit(1); });
