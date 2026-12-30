// A real screenshot of a product's public page for a 3D short (pipeline/objects3d.py screenshot()).
// node shot3d.cjs <chrome exe> <https url> <out.png> <width> <height> <device scale>
// Python has already refused anything that is not https on a public host; here every request to a private or local
// address is blocked too (a redirect can't reach this PC's network), and cookie banners are hidden before the shot.
const puppeteer = require("puppeteer-core");

const [, , exe, url, out, w, h, dpr] = process.argv;
const PRIVATE = /^(localhost|127\.|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|0\.|\[?::1\]?$|\[?f[cd][0-9a-f]{2}:|.*\.(local|internal|lan|ts\.net|localhost)$)/i;

(async () => {
  const browser = await puppeteer.launch({ executablePath: exe, headless: true, args: ["--hide-scrollbars", "--mute-audio", "--no-first-run"] });
  try {
    const page = await browser.newPage();
    await page.setViewport({ width: +w, height: +h, deviceScaleFactor: +dpr, isMobile: +w < 600, hasTouch: +w < 600 });
    await page.setRequestInterception(true);
    page.on("request", (req) => {
      let host = "";
      try { const u = new URL(req.url()); host = u.hostname; if (!["https:", "data:", "blob:"].includes(u.protocol)) return req.abort(); } catch { return req.abort(); }
      if (host && PRIVATE.test(host)) return req.abort();
      req.continue();
    });
    const res = await page.goto(url, { waitUntil: "networkidle2", timeout: 35000 }).catch(() => null);
    if (res && res.status() >= 400) throw new Error(`the page answered ${res.status()}`); // never a "not found" page in a video
    await page.evaluate(() => { // cookie / consent banners and sticky overlays out of the picture
      const words = /cookie|consent|gdpr|privacy choices|accept all/i;
      document.querySelectorAll("div,section,aside,dialog,[role=dialog]").forEach((el) => {
        const s = getComputedStyle(el);
        if ((s.position === "fixed" || s.position === "sticky") && words.test(el.innerText || "") && (el.innerText || "").length < 1500) el.remove();
      });
    }).catch(() => {});
    const people = () => page.evaluate(() => { // never a real person: profile pictures, user names next to them and e-mail addresses go
      document.querySelectorAll("img").forEach((im) => { if (/avatar|gravatar/i.test(`${im.src} ${im.className} ${im.alt} ${im.dataset.testid || ""}`)) im.style.visibility = "hidden"; });
      document.querySelectorAll('[data-testid*="avatar" i],[data-hovercard-type="user"],[rel~="author"],.commit-author,.author').forEach((el) => { el.style.visibility = "hidden"; });
      document.querySelectorAll('a[href*="/commits?author="],a[href*="?author="]').forEach((el) => { el.style.visibility = "hidden"; });
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (w.nextNode()) { const n = w.currentNode; if (n.data.includes("@")) n.data = n.data.replace(/(Author:\s*)?([\w.\- ]*<)?[\w.+-]+@[\w-]+\.[\w.]+>?/g, (m, au) => (au || "") + "\u2022\u2022\u2022\u2022\u2022"); }
    }).catch(() => {});
    await people();
    await new Promise((r) => setTimeout(r, 1200));
    await people(); // what loaded late
    await page.screenshot({ path: out, type: "png" });
  } finally {
    await browser.close();
  }
})().catch((e) => { console.error(String(e && e.message || e)); process.exit(1); });
