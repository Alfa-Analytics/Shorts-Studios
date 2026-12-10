// Posts ONE video to Reddit with the owner's saved sign-in (OWNER 2026-12-10: "add a button for reddit as well same as
// facebook"). Only ever started by that click (pipeline/publish.post_reddit); never on a schedule, never several at once.
//
//   node reddit_post.cjs <job.json>     job = {video, title, subreddit, profile, dry}
//
// subreddit = a community name (no r/), or "profile" = the owner's own Reddit profile. Chrome opens with the owner's
// saved sign-in (C:/posting-automation/data/chrome-profile, used in place, never copied), Chrome's sandbox ON.
// Steps: submit page (video type) -> stop if the community's rules ban AI-made content -> title -> video -> wait until
// Reddit enables Post (a community that needs a flair or takes no videos never does: stop, nothing posted) -> Post ->
// the new post's link. dry = everything except the Post click (a check that nothing is posted).
// stdout: {"step": ...} lines while it works, then ONE {"ok": true, "url": ...} or {"ok": false, "error": ...}.
// Reddit is not told the post is automated; its terms don't allow that, the owner chose it knowing the risk.
const fs = require("fs");
const { chromium } = require("C:/posting-automation/node_modules/playwright-core");

const say = (o) => console.log(JSON.stringify(o));
const step = (s) => say({ step: s });
const AI_BAN = /\b(no ai\b|ai[- ]generated|ai[- ]made|ai[- ]content|ai[- ]slop|chatgpt[- ]generated)/i;

async function main() {
  const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  if (!fs.existsSync(job.video)) throw new Error("the video file is missing");
  if (!job.title) throw new Error("the Reddit title is empty");
  if (!/^(profile|[A-Za-z0-9_]{2,21})$/.test(job.subreddit || "")) throw new Error("give a subreddit name like dataengineering");
  step("opening Chrome with your Reddit sign-in");
  const ctx = await chromium.launchPersistentContext(job.profile, {
    channel: "chrome", headless: false, viewport: null, chromiumSandbox: true,
    ignoreDefaultArgs: ["--enable-automation"],
    args: ["--disable-blink-features=AutomationControlled", "--start-maximized"],
  });
  try {
    const page = ctx.pages()[0] || (await ctx.newPage());
    page.setDefaultTimeout(30000);
    await page.goto("https://www.reddit.com/", { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(3000);
    if (!(await ctx.cookies("https://www.reddit.com")).some((c) => c.name === "reddit_session")) {
      throw new Error("Reddit is signed out in the posting Chrome: sign in there once, then try again");
    }
    let where = `r/${job.subreddit}`, submit = `https://www.reddit.com/r/${job.subreddit}/submit/?type=IMAGE`;
    if (job.subreddit === "profile") {
      const me = await page.evaluate(() => fetch("/api/me.json", { credentials: "include" }).then((r) => r.json()).catch(() => ({})));
      const name = (me && (me.data || me).name) || "";
      if (!name) throw new Error("couldn't read your Reddit user name, so nothing was posted");
      where = `your profile (u/${name})`;
      submit = `https://www.reddit.com/user/${name}/submit/?type=IMAGE`;
    }

    step(`opening ${where}`);
    await page.goto(submit, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(5000);
    if (/\/login/.test(page.url())) throw new Error("Reddit is signed out in the posting Chrome: sign in there once, then try again");
    if (job.subreddit !== "profile") {
      const body = await page.locator("body").innerText().catch(() => "");
      const hit = body.match(AI_BAN);
      if (hit) throw new Error(`${where}'s rules ban AI-made content ("${hit[0]}"), so nothing was posted: pick another subreddit`);
    }

    step("writing the title");
    const title = page.locator('textarea[name="title"]').first();
    await title.waitFor({ timeout: 30000 });
    await title.click();
    await page.keyboard.insertText(job.title.slice(0, 300));

    step("adding the video");
    const input = page.locator('input[type="file"]').first();  // Playwright reaches into Reddit's shadow DOM
    await input.waitFor({ state: "attached", timeout: 30000 });
    await input.setInputFiles(job.video);

    step("waiting for Reddit to take the video");
    const post = page.locator("#inner-post-submit-button").first();
    await post.waitFor({ state: "attached", timeout: 30000 });
    let ok = false;
    for (let t = 0; t < 120 && !ok; t++) { ok = await post.isEnabled().catch(() => false); if (!ok) await page.waitForTimeout(2500); }  // up to 5 minutes
    if (!ok) {
      const flair = await page.getByText(/flair/i).first().isVisible().catch(() => false);
      throw new Error(`Reddit never enabled Post in ${where}` + (flair ? ": it needs a flair, post this one by hand or pick another subreddit" : ": it may not take videos"));
    }
    if (job.dry) { say({ ok: true, dry: true, url: "", where }); return; }

    step("posting");
    await post.click();
    // From here on it IS posted: whatever happens next, say ok (the app marks it posted, so it is never posted twice)
    let url = "";
    try {
      await page.waitForURL(/\/comments\//, { timeout: 300000 });
      url = page.url().split("?")[0];
    } catch (e) { /* posted; only the link is unknown */ }
    say({ ok: true, url: url || submit.replace(/submit\/.*$/, ""), where });
  } finally {
    await ctx.close().catch(() => {});
  }
}

main().catch((e) => { say({ ok: false, error: String(e.message || e).split("\n")[0] }); process.exit(1); });
