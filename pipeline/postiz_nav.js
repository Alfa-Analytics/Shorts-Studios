/* Shorts Studio -> Postiz: a "Content" item in Postiz's left menu (OWNER 2026-12-02).
 *
 * C:\postiz\nginx.autologin.conf (make_nginx_autologin.py) adds <script src="http://127.0.0.1:8765/postiz-nav.js"> to
 * every Postiz page. This script copies the look of Postiz's own "Media" menu item, names it "Content", and on click
 * lays Shorts Studio's Content screen (http://127.0.0.1:8765/?embed=content) over Postiz's main panel, so the menu
 * stays. Any other menu item closes it. Postiz's code is not changed or copied; when Shorts Studio is off, the item
 * is simply not there.
 *
 * On the Agent page it also puts the model picker (http://127.0.0.1:8765/agent-picker: Qwen 3.8 in LM Studio, Claude,
 * Codex) next to the "Agent" title, in a small frame so it talks to Shorts Studio directly.
 *
 * OWNER 2026-12-04: a second item, "Timeline" (/?embed=timeline): the videos in the Finalized / Educational Shorts
 * folders, the supervisor's verdict, when each is planned and whether it has been posted.
 *
 * OWNER 2026-12-04 ("a separate section for videos where the supervisor can approve them, shown in the calendar"): a
 * "Videos" item first: the shorts gallery (pipeline/gallery.py, ?embed=1) where the supervisor approves, asks for
 * changes, rejects and edits captions; approved videos become calendar drafts. Postiz is on the tailnet, so this
 * script is served by the gallery (https://<host>:5443/postiz-nav.js) and works on every tailnet device; the gallery
 * puts window.__ssLocal = true in front of it only for this PC, the one place Shorts Studio (127.0.0.1:8765) exists,
 * so Content, Timeline and the Agent's model picker are added only here.
 *
 * OWNER 2026-12-07 ("combine it with the content calendar and make it one simple thing"): "Make videos" first = the whole
 * of Shorts Studio (?embed=studio). The menu follows the work: Make videos -> Videos (approve) -> Timeline -> Today ->
 * Content -> Reddit. Timeline, Today, Content and Reddit are on this PC only (they need 127.0.0.1:8765). OWNER 2026-12-07
 * ("Everyone with the link"): Make videos is on every device, through the gallery's /studio/ pass-through.
 */
(() => {
  if (window.__ssContent) return;
  window.__ssContent = true;
  const STUDIO = "http://127.0.0.1:8765";
  const SRC = (document.currentScript && document.currentScript.src) || "";
  const GALLERY = SRC && !SRC.startsWith(STUDIO) ? new URL(SRC).origin : "http://127.0.0.1:8766";
  const LOCAL = !!window.__ssLocal || SRC.startsWith(STUDIO);
  const ON = ["text-textItemFocused", "bg-boxFocused"], OFF = "text-textItemBlur";
  const SVG = (inner) => '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="21" viewBox="0 0 20 21" fill="none">' + inner + "</svg>";
  const ALL = [
    // OWNER 2026-12-07 ("combine it with the content calendar ... make it one simple thing"): ALL of Shorts Studio (make a
    // short, LinkedIn projects, explain a topic, edit, colours, models, the player with Keep / Discard) right here
    // OWNER 2026-12-09: THIS PC only again (was "Everyone with the link" 2026-12-07): outside users sign up on the
    // customer site (/app/ on the gallery's public address) instead; the gallery refuses /studio/ to the public
    // OWNER 2026-12-16 ("make sure this is accessed by everyone ... and everything"): Make videos, Timeline, Today,
    // Content and Reddit are on every device again, through the gallery's /studio/ pass-through (Today without its
    // one-click Post buttons: those post with the owner's own sign-ins, so they stay on this PC)
    { key: "studio", label: "Make videos", title: "Make videos: make a short, check it, then Keep it (it goes to Videos for approval) or Discard it", everywhere: true,
      icon: SVG('<rect x="2.5" y="4.5" width="11" height="11" rx="2.5" stroke="currentColor" stroke-width="1.5"/>' +
                '<path d="M13.5 8.5l4-2.5v8l-4-2.5" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>' +
                '<path d="M8 7.5v5M5.5 10h5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>') },
    // OWNER 2026-12-18: "News scripts": the daily scripts to record; an uploaded recording becomes a video by itself.
    // It opens ALL of Make videos on its News scripts tab, so the job panel and the player (Keep / Discard) stay there.
    { key: "news", label: "News scripts", title: "News scripts: record a script, upload it next to the script, and the video is made for you", everywhere: true,
      icon: SVG('<path d="M5 2.5h7l3.5 3.5v11.5H5z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>' +
                '<path d="M7.5 9h5M7.5 12h5M7.5 15h3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>') },
    { key: "videos", label: "Videos", title: "Videos: watch each short, approve it (it goes into the calendar), ask for changes, edit captions",
      url: GALLERY + "/?embed=1", everywhere: true,
      icon: SVG('<rect x="2.5" y="4" width="15" height="13" rx="2.5" stroke="currentColor" stroke-width="1.5"/>' +
                '<path d="M8.5 8.2v4.6l4-2.3z" fill="currentColor"/>') },
    { key: "timeline", label: "Timeline", title: "Timeline: what was approved, when it is planned, and what you have posted", everywhere: true,
      icon: SVG('<path d="M5 3v15" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>' +
                '<circle cx="5" cy="6" r="2" fill="currentColor"/><circle cx="5" cy="14" r="2" stroke="currentColor" stroke-width="1.5" fill="#000"/>' +
                '<path d="M9.5 6h7.5M9.5 14h5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>') },
    // OWNER 2026-12-07: "Today": what to post today + a Publish button per platform (this PC only: it really posts)
    { key: "today", label: "Today", title: "Today: what you have to post today: copy the caption, post it yourself, then mark it posted", everywhere: true,
      icon: SVG('<rect x="3" y="4" width="14" height="13.5" rx="2.5" stroke="currentColor" stroke-width="1.5"/>' +
                '<path d="M3 8h14M7 2.5v3M13 2.5v3" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>' +
                '<path d="M7.2 12.6l1.9 1.9 3.8-3.9" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>') },
    { key: "content", label: "Content", title: "Content: every post per platform, with its caption", everywhere: true,
      icon: SVG('<path d="M3 4.5h14M3 10.5h14M3 16.5h9" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>' +
                '<rect x="13.5" y="13" width="4" height="5" rx="1" stroke="currentColor" stroke-width="1.5"/>') },
    // OWNER 2026-12-07: "Reddit": engineering notes -> screen-recording script + Reddit post, under the owner's Reddit rules
    { key: "reddit", label: "Reddit", title: "Reddit: turn engineering notes into a screen-recording script and a Reddit post (your Reddit rules, checked)", everywhere: true,
      icon: SVG('<path d="M4 4.5h12a1.5 1.5 0 0 1 1.5 1.5v7a1.5 1.5 0 0 1-1.5 1.5H9l-3.5 3v-3H4A1.5 1.5 0 0 1 2.5 13V6A1.5 1.5 0 0 1 4 4.5z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>' +
                '<path d="M6.5 8.5h7M6.5 11h4.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>') },
  ];  // prettier-ignore
  const ITEMS = ALL.filter((it) => it.everywhere || LOCAL);
  // OWNER 2026-12-09 ("love alfa studio, the content calendar should be named that"): the tab / window title says
  // "Alfa Studio · <page>" instead of "Postiz <page>" (only the title in the browser; Postiz's code is not changed)
  const BRAND = "Alfa Studio";
  function brand() {
    const t = document.title || "";
    if (!/postiz/i.test(t)) return;
    const rest = t.replace(/postiz/gi, "").replace(/^[\s|·:-]+|[\s|·:-]+$/g, "");
    document.title = rest ? BRAND + " · " + rest : BRAND;
  }
  let open = null, swapped = [];
  const wraps = {};

  const menu = () => { const cal = document.querySelector('a[href="/launches"]'); return cal ? cal.parentElement : null; };
  function panel() {  // Postiz's main panel: the box next to the menu column
    let el = menu();
    while (el && el.parentElement) {
      const kids = [...el.parentElement.children];
      if (kids.length === 2 && kids[0] === el) return kids[1];
      el = el.parentElement;
    }
    return null;
  }
  function place() {
    const p = panel(), wrap = open && wraps[open];
    if (!wrap || !p) return;
    const b = p.getBoundingClientRect();
    Object.assign(wrap.style, { left: b.left + "px", top: b.top + "px", width: b.width + "px", height: b.height + "px" });
  }
  function mark() {  // our open item looks selected; the page's own selected item looks unselected while we are open
    swapped.forEach((a) => { a.classList.remove(OFF); a.classList.add(...ON); });
    swapped = [];
    const mine = [...document.querySelectorAll("[data-ss-content]")];
    mine.forEach((me) => { const on = open === me.dataset.ssContent; me.classList.toggle(OFF, !on); ON.forEach((c) => me.classList.toggle(c, on)); });
    if (open) (menu() ? [...menu().querySelectorAll("a")] : []).forEach((a) => {
      if (!a.dataset.ssContent && a.classList.contains(ON[0])) { a.classList.remove(...ON); a.classList.add(OFF); swapped.push(a); }
    });
  }
  // OWNER 2026-12-30 ("it doesnt loads fully when the pc is rebooted"): after a restart the page can be open before our own
  // server answers, and the panel stayed broken until a manual refresh. The gallery and Shorts Studio run in one program, so
  // the gallery's icon tells whether it is up (an <img> fails on a 502 too). Until it is, a note covers the panel; then it loads.
  function heal(w) {
    const f = w.querySelector("iframe"), src = f.src;
    let note = null;
    const probe = () => {
      const img = new Image();
      let done = false;
      const end = (ok) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        if (ok) { if (note) { note.remove(); note = null; f.src = "about:blank"; setTimeout(() => { f.src = src; }, 50); } return; }
        if (!note) {
          note = document.createElement("div");
          note.textContent = "Starting up. This page opens by itself in a moment.";
          Object.assign(note.style, { position: "absolute", inset: "0", display: "flex", alignItems: "center", justifyContent: "center",
                                      padding: "24px", textAlign: "center", background: "#101114", color: "#d7dae0", font: "16px/1.5 system-ui, sans-serif" });
          w.appendChild(note);
        }
        setTimeout(probe, 4000);
      };
      const timer = setTimeout(() => end(false), 15000);  // a slow phone line is not an outage: wait long before saying so
      img.onload = () => end(true);
      img.onerror = () => end(false);
      img.src = GALLERY + "/favicon.ico?up=" + Date.now();
    };
    probe();
  }
  function show(key, deep) {  // key = "videos" | "content" | "timeline" | null (closed); deep = "<section>/<file>" for Videos
    open = key;
    if (key && !wraps[key]) {
      const w = document.createElement("div");
      w.id = "ss-" + key + "-panel";
      Object.assign(w.style, { position: "fixed", zIndex: 999, borderRadius: "12px", overflow: "hidden", background: "#101114" });
      const it = ITEMS.find((x) => x.key === key);
      const src = (it.url || (LOCAL ? STUDIO + "/?embed=" : GALLERY + "/studio/?embed=") + (it.embed || key)) + (deep ? "#v=" + deep : "");
      w.innerHTML = `<iframe src="${src}" title="${key}" allow="clipboard-write" style="border:0;width:100%;height:100%;display:block"></iframe>`;
      document.body.appendChild(w);
      wraps[key] = w;
      heal(w);
    }
    else if (key && wraps[key]) {  // shown again: let it refresh its list (Videos: a video just kept in Make videos)
      const f = wraps[key].querySelector("iframe");
      try { f.contentWindow.postMessage("ss-refresh", "*"); } catch (e) { /* not loaded yet */ }
    }
    Object.entries(wraps).forEach(([k, w]) => { w.style.display = k === key ? "block" : "none"; });
    place();
    mark();
    analyticsPanel();
    const h = key ? "#" + key : "";
    if (location.hash !== h) history.replaceState(history.state, "", location.pathname + location.search + h);
  }
  function addItem() {
    const m = menu();
    if (!m || m.querySelector("[data-ss-content]")) return;
    let after = m.querySelector('a[href="/media"]') || m.lastElementChild;
    if (!after) return;
    const model = after;
    for (const it of ITEMS) {
      const a = model.cloneNode(true);
      a.dataset.ssContent = it.key;
      a.title = it.title;
      a.setAttribute("href", "#" + it.key);
      const svg = a.querySelector("svg");
      if (svg) svg.outerHTML = it.icon;
      const label = [...a.querySelectorAll("div")].find((d) => !d.querySelector("*") && d.textContent.trim());
      if (label) label.textContent = it.label;
      a.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); show(it.key); });
      after.after(a);
      after = a;
    }
    mark();
  }
  function addPicker() {  // the Agent page: "Model [Qwen 3.8 / Claude / Codex]" next to its title
    const here = LOCAL && location.pathname.startsWith("/agents");
    const old = document.getElementById("ss-agent-picker");
    if (!here) { if (old) old.remove(); return; }
    const h1 = panel() && panel().querySelector("h1");
    if (!h1 || (old && old.previousElementSibling === h1)) return;
    if (old) old.remove();
    const f = document.createElement("iframe");
    f.id = "ss-agent-picker";
    f.src = `${STUDIO}/agent-picker`;
    f.title = "Agent model";
    Object.assign(f.style, { border: "0", width: "520px", maxWidth: "60%", height: "40px", marginLeft: "24px", alignSelf: "center",
                             background: "transparent", colorScheme: "normal", flex: "none" });  // prettier-ignore
    f.setAttribute("allowtransparency", "true");
    h1.after(f);
  }
  // OWNER 2026-12-10 ("fetches the analytics and show it in the analytics tab"): Postiz's own Analytics is empty (its
  // channels are placeholders), so its page shows our YouTube numbers (gallery /analytics, read-only) on every device
  function analyticsPanel() {
    const here = location.pathname.startsWith("/analytics") && !open, p = panel();
    let w = document.getElementById("ss-analytics-panel");
    if (!here || !p) { if (w) w.style.display = "none"; return; }
    if (!w) {
      w = document.createElement("div");
      w.id = "ss-analytics-panel";
      Object.assign(w.style, { position: "fixed", zIndex: 998, borderRadius: "12px", overflow: "hidden", background: "#15171b" });
      w.innerHTML = `<iframe src="${GALLERY}/analytics" title="Analytics" style="border:0;width:100%;height:100%;display:block"></iframe>`;
      document.body.appendChild(w);
      heal(w);
    }
    const b = p.getBoundingClientRect();
    Object.assign(w.style, { display: "block", left: b.left + "px", top: b.top + "px", width: b.width + "px", height: b.height + "px" });
  }
  document.addEventListener("click", (e) => {  // any other Postiz link closes the Content screen
    const a = e.target.closest && e.target.closest("a[href]");
    if (open && a && !a.dataset.ssContent) show(null);
  }, true);
  window.addEventListener("resize", () => { place(); analyticsPanel(); });
  window.addEventListener("popstate", () => { if (open && location.hash !== "#" + open) show(null); });
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; brand(); addItem(); addPicker(); analyticsPanel(); if (open) { place(); mark(); } });
  }).observe(document.documentElement, { childList: true, subtree: true });
  brand();
  addItem();
  addPicker();
  analyticsPanel();
  // #videos=<section>/<file>: a video link copied in Videos opens that video
  const start = ITEMS.find((it) => location.hash === "#" + it.key || location.hash.startsWith("#" + it.key + "="));
  if (start) show(start.key, location.hash.slice(start.key.length + 2) || null);
})();
