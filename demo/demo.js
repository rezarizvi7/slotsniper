// Live-demo backend: answers the dashboard's /api/* calls inside the browser, so the real
// dashboard page (slotsniper/web/index.html) runs with no server. It mirrors:
//   mock_portal/server.py  -> the pretend laundry portal (machines flip between "In use" and "Available")
//   slotsniper/pagewatch.py -> alerts when words show up, words go away, or the page changes
//   slotsniper/watcher.py  -> poll loop: read -> compare with last time -> notify / book
//   slotsniper/book.py     -> practice mode vs. a real "Reserve" click, which counts as a try
//   slotsniper/dashboard.py -> adding, editing and removing links
// A web page can't open other websites, so it watches practice pages that visitors can edit.
// The practice pages never half-load, so there's no second read to confirm a change.
// demo/build.py inlines this file into demo/index.html.
(() => {
  const now = () => Date.now() / 1000;
  const pick = (a) => a[Math.floor(Math.random() * a.length)];

  // ---------------- pretend portal (mock_portal/server.py) ----------------
  const LAUNDRY = "https://washlife.example.edu/west-hall";
  const MACHINES = {};
  for (const [kind, n] of [["Washer", 4], ["Dryer", 3]])
    for (let i = 1; i <= n; i++) MACHINES[`${kind} ${i}`] = "In use · 30 min left";
  function freeOne() {
    const busy = Object.keys(MACHINES).filter((k) => MACHINES[k].startsWith("In use"));
    if (busy.length) MACHINES[pick(busy)] = "Available";
  }
  function flip() {
    const free = Object.keys(MACHINES).filter((k) => MACHINES[k] === "Available");
    freeOne();
    if (free.length && Math.random() < 0.5) MACHINES[pick(free)] = `In use · ${5 + Math.floor(Math.random() * 51)} min left`;
    renderPortal();
  }
  setInterval(flip, 6000);
  function reserve(name, who) {
    if (MACHINES[name] !== "Available") return false;
    MACHINES[name] = who === "bot" ? "Reserved by you" : "In use · 45 min left";
    renderPortal();
    return true;
  }

  // ---------------- practice pages visitors can edit ----------------
  const PAGES = [
    { id: "tickets", title: "Concert tickets", url: "https://tickets.example.com/spring-fest",
      text: "Spring Fest\nSaturday, 7 PM · Main Quad\nStudent ticket: $15\nSold out",
      flip: ["Sold out", "Buy tickets"], buttons: ["Put tickets on sale", "Sell out again"],
      watch: "gone", words: "Sold out" },
    { id: "class", title: "Class page", url: "https://classes.example.edu/cs-101",
      text: "CS 101 · Intro to Programming\nSection 02 · Tue/Thu 10:00 AM\nClass full\nWaitlist: 12 students",
      flip: ["Class full", "Seats open"], buttons: ["Open some seats", "Fill the class"],
      watch: "appears", words: "Seats open" },
  ];
  const sameUrl = (a, b) => a.replace(/\/+$/, "").toLowerCase() === b.replace(/\/+$/, "").toLowerCase();
  const pageAt = (url) => PAGES.find((p) => sameUrl(p.url, url));
  function textAt(url) {
    const page = pageAt(url);
    return page ? page.text : Object.entries(MACHINES).map(([name, st]) => `${name}\n${name}: ${st}`).join("\n");
  }

  // ---------------- page watches (slotsniper/pagewatch.py) ----------------
  function contains(text, phrase) {
    const words = phrase.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
    return new RegExp(`(?<![\\p{L}\\p{N}_])${words}(?![\\p{L}\\p{N}_])`, "iu").test(text);
  }
  function evaluate(w, text, mem) {
    if (w.kind === "change") {
      const lines = [...new Set(text.split("\n").map((l) => l.trim().replace(/\s+/g, " ")).filter(Boolean))];
      const before = mem.lines;
      if (!before) { mem.lines = lines; return { met: false, detail: "Saved how the page looks now. Waiting for it to change." }; }
      const added = lines.filter((l) => !before.includes(l)), removed = before.filter((l) => !lines.includes(l));
      if (!added.length && !removed.length) return { met: false, detail: "No change" };
      mem.lines = lines;
      const diff = [...added.slice(0, 5).map((l) => `+ ${l.slice(0, 140)}`), ...removed.slice(0, 5).map((l) => `- ${l.slice(0, 140)}`)];
      return { met: true, detail: "The page changed", alert: `The page changed:\n${diff.join("\n")}` };
    }
    const here = contains(text, w.text);
    let met = here, detail = here ? `“${w.text}” is on the page` : `“${w.text}” isn't on the page yet`;
    if (w.kind === "gone") {
      mem.seen = mem.seen || here;                                             // a typo must never look like a hit
      met = mem.seen && !here;
      detail = here ? `“${w.text}” is still on the page` : met ? `“${w.text}” is gone from the page`
        : `“${w.text}” hasn't been on the page yet. Check the spelling.`;
    }
    const alert = met && !mem.met ? detail : null;
    mem.met = met;
    return { met, detail, alert };
  }

  // ---------------- watcher (slotsniper/watcher.py) ----------------
  const EVERY = 3;  // the real app waits 30 seconds or more between checks of links you add
  const alerts = [];
  const notify = (text) => { alerts.push({ time: now(), text }); if (alerts.length > 200) alerts.shift(); };
  const rx = (s) => s.startsWith("(?i)") ? new RegExp(s.slice(4), "i") : new RegExp(s);
  const targets = [];
  function makeTarget(name, title, url, watch, settings = {}) {
    const t = {
      name, title, url, watch, running: false, timer: null, nextPoll: null, lastPoll: null, error: null,
      result: null, activity: [], slots: [], mem: {}, open: {}, booked: [], attempts: [],
      settings: { every_seconds: EVERY, label_matches: "", action: "notify", dry_run: true, max_bookings: 1, ...settings },
    };
    targets.push(t);
    return t;
  }
  const note = (t, text, hit = false) => {
    t.activity.push({ time: now(), text, hit });
    if (t.activity.length > 30) t.activity.shift();
  };

  function pollSlots(t) {
    const s = t.settings;
    if (!sameUrl(t.url, LAUNDRY)) {
      t.error = "no list of slots found on this page. If it is not a booking page, remove it and watch it for words or changes instead";
      note(t, `Check failed: ${t.error}`);
      return;
    }
    let slots = Object.entries(MACHINES).map(([name, status]) => ({
      id: name, label: name, status: `${name} ${status} Reserve`, available: status === "Available", source: "dom",
    }));
    if (s.label_matches) slots = slots.filter((x) => rx(s.label_matches).test(x.label));
    const fresh = slots.filter((x) => x.available && !t.open[x.id]);           // State.newly_open
    t.open = Object.fromEntries(slots.map((x) => [x.id, x.available]));
    t.slots = slots; t.lastPoll = now();
    const open = slots.filter((x) => x.available).length;
    note(t, `${slots.length} found, ${open} open${fresh.length ? `, ${fresh.length} just opened` : ""}`, fresh.length > 0);
    for (const slot of fresh) {                                                // TargetWatcher.on_open
      const msg = `[${t.title}] ✅ ${slot.label} just opened (${slot.status})\n${t.url}`;
      if (s.action !== "book" || t.attempts.length >= s.max_bookings) { notify(msg); continue; }
      let detail;
      if (s.dry_run) detail = `Practice mode: would have clicked “Reserve” for ${slot.label}`;
      else {
        t.attempts.push(slot.id);                                              // counted before the click
        if (reserve(slot.label, "bot")) { t.booked.push(slot.id); detail = "Booked! The site confirmed it."; }
        else detail = "Tried to book, but the site didn't clearly confirm it. Check it yourself.";
      }
      notify(`${msg}\n🤖 Booking: ${detail}`);
    }
  }
  function poll(t) {
    t.error = null;
    if (t.watch.kind === "slots") return pollSlots(t);
    const r = evaluate(t.watch, textAt(t.url), t.mem);
    t.result = { met: r.met, detail: r.detail };
    t.lastPoll = now();
    note(t, r.detail, !!r.alert);
    if (r.alert) notify(`[${t.title}] 👀 ${r.alert}\n${t.url}`);
  }
  function check(t) { poll(t); schedule(t); }
  function schedule(t) {
    clearTimeout(t.timer);
    if (!t.running) return;
    const delay = Math.max(2, t.settings.every_seconds + (Math.random() * 2 - 1) * 0.5);  // next_delay with jitter
    t.nextPoll = now() + delay;
    t.timer = setTimeout(() => check(t), delay * 1000);
  }
  function start(t) {
    if (t.running) return;
    // What it remembers about the page survives a restart; the live view starts over.
    Object.assign(t, { running: true, lastPoll: null, nextPoll: null, error: null, result: null, activity: [], slots: [] });
    t.timer = setTimeout(() => check(t), 900 + Math.random() * 600);           // pages take a moment to load
  }
  function stop(t) { t.running = false; t.nextPoll = null; t.error = null; clearTimeout(t.timer); }

  // ---------------- dashboard API (slotsniper/dashboard.py) ----------------
  function readUrl(value) {
    let url = String(value || "").trim();
    if (!url.includes("://")) url = `https://${url}`;
    let ok = false;
    try { const u = new URL(url); ok = /^https?:$/.test(u.protocol) && !!u.hostname; } catch { /* not a link */ }
    if (!ok) throw new Error("the link must be a web address, like https://example.com");
    if (!pageAt(url) && !sameUrl(url, LAUNDRY))
      throw new Error("This demo can't open real websites. Use a practice page below, or get the free app on GitHub to watch this link.");
    return url;
  }
  function readWatch(kind, text) {
    const w = { kind: kind || "change", text: String(text || "").trim() };
    if ((w.kind === "appears" || w.kind === "gone") && !w.text) throw new Error("type the words to look for");
    return w;
  }
  function add(b) {
    const url = readUrl(b.url), watch = readWatch(b.watch, b.text);
    const title = String(b.title || "").trim() || new URL(url).hostname;
    const base = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "slot";
    let name = base;
    for (let n = 2; targets.some((t) => t.name === name); n++) name = `${base}-${n}`;
    start(makeTarget(name, title, url, watch));
    return name;
  }
  function saveSettings(t, b) {
    const filter = String(b.label_matches || "").trim();
    if (filter) { try { rx(filter); } catch { throw new Error("That slot filter isn't a valid pattern."); } }
    const watch = t.watch.kind === "slots" ? t.watch : readWatch(b.watch, b.text);
    if (JSON.stringify(watch) !== JSON.stringify(t.watch)) t.mem = {};         // watching for something new
    t.watch = watch;
    Object.assign(t.settings, {
      every_seconds: Math.max(2, Number(b.every_seconds) || EVERY),
      label_matches: filter,
      action: b.action === "book" ? "book" : "notify",
      dry_run: !!b.dry_run, max_bookings: Math.max(1, Math.floor(Number(b.max_bookings)) || 1),
    });
    if (t.running) { stop(t); start(t); }
  }
  function status() {
    return {
      channels: ["dashboard"], vision: false,
      alerts: [...alerts].reverse().slice(0, 50),
      targets: targets.map((t) => ({
        name: t.name, title: t.title, url: t.url, watch: t.watch, running: t.running,
        status: !t.running ? "stopped" : t.error ? "error" : t.lastPoll === null ? "starting" : "watching",
        result: t.result, activity: [...t.activity].reverse(), next_poll: t.nextPoll, error: t.error,
        last_poll: t.lastPoll, has_shot: false, booked: t.booked, attempts: t.attempts.length,
        slots: t.slots, settings: { url: t.url, ...t.settings },
      })),
    };
  }
  const json = (body, code = 200) => new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    if (!u.startsWith("/api/")) return realFetch(url, opts);
    await new Promise((r) => setTimeout(r, 60));
    const body = () => JSON.parse(opts.body || "{}");
    try {
      if (u === "/api/status") return json(status());
      if (u === "/api/test-alert") { notify("slotsniper test notification 👋"); return json({ ok: true }); }
      if (u === "/api/targets") return json({ ok: true, name: add(body()) });
      const [, name, action] = u.match(/^\/api\/targets\/([^/]+)\/([a-z-]+)/) || [];
      const t = targets.find((x) => x.name === decodeURIComponent(name || ""));
      if (t && action === "start") start(t);
      else if (t && action === "stop") stop(t);
      else if (t && action === "check") { if (t.running) check(t); }
      else if (t && action === "settings") saveSettings(t, body());
      else if (t && action === "remove") { stop(t); targets.splice(targets.indexOf(t), 1); }
      else return json({ ok: false, error: "Not available in the live demo" }, 404);
      return json({ ok: true });
    } catch (e) {
      return json({ ok: false, error: e.message }, 400);
    }
  };

  // ---------------- practice-page panels ----------------
  function renderPortal() {
    const ul = document.getElementById("portal-list");
    if (!ul) return;
    ul.innerHTML = "";
    for (const [name, st] of Object.entries(MACHINES)) {
      const li = document.createElement("li");
      const free = st === "Available";
      li.innerHTML = `<b></b><span></span><button class="btn">Reserve</button>`;
      li.querySelector("b").textContent = name;
      li.querySelector("span").textContent = st;
      li.className = free ? "free" : st === "Reserved by you" ? "mine" : "";
      const btn = li.querySelector("button");
      btn.disabled = !free;
      btn.title = "Take it before slotsniper does";
      btn.onclick = () => reserve(name, "human");
      ul.append(li);
    }
  }
  function fillForm(url, title, watch, words) {
    const form = document.getElementById("add-form");
    form.link.value = url;
    form.label.value = title;
    form.watch.value = watch;
    form.watch.dispatchEvent(new Event("change", { bubbles: true }));          // shows the words box
    form.words.value = words;
    document.getElementById("add-error").textContent = "";
    form.scrollIntoView({ block: "start" });
    document.getElementById("add-button").focus({ preventScroll: true });
  }
  function renderPages() {
    const host = document.getElementById("practice-pages");
    for (const p of PAGES) {
      const el = document.createElement("div");
      el.className = "practice-page";
      el.innerHTML = `<label></label><code></code><textarea rows="5" spellcheck="false"></textarea>
        <div class="actions"><button class="btn primary"></button><button class="btn">Watch this page</button></div>`;
      const [label, code, box] = ["label", "code", "textarea"].map((s) => el.querySelector(s));
      const [change, use] = el.querySelectorAll("button");
      label.textContent = p.title;
      label.htmlFor = box.id = `page-${p.id}`;
      code.textContent = p.url;
      box.value = p.text;
      change.id = `flip-${p.id}`;
      use.id = `use-${p.id}`;
      const sync = () => { change.textContent = p.buttons[contains(p.text, p.flip[1]) ? 1 : 0]; };
      box.oninput = () => { p.text = box.value; sync(); };
      change.onclick = () => {
        const [from, to] = contains(p.text, p.flip[1]) ? [p.flip[1], p.flip[0]] : p.flip;
        // Swap the status line, or add it back if it was edited away.
        const at = p.text.toLowerCase().indexOf(from.toLowerCase());
        p.text = box.value = at < 0 ? `${p.text}\n${to}`.trim() : p.text.slice(0, at) + to + p.text.slice(at + from.length);
        sync();
      };
      use.onclick = () => fillForm(p.url, p.title, p.watch, p.words);
      sync();
      host.append(el);
    }
  }

  // Start with two watches already running, so there's something to see right away.
  start(makeTarget("laundry-west", "Laundry · West Hall", LAUNDRY, { kind: "slots", text: "" },
    { label_matches: "(?i)washer", action: "book" }));
  start(makeTarget("spring-fest", "Spring Fest tickets", PAGES[0].url, { kind: "gone", text: "Sold out" }));

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("free-one").onclick = () => { freeOne(); renderPortal(); };
    document.getElementById("use-laundry").onclick = () => fillForm(LAUNDRY, "All laundry machines", "slots", "");
    const url = document.querySelector('#settings-form input[name="url"]');
    url.readOnly = true;
    url.title = "You can't change the link in the demo. Add another practice page instead.";
    renderPages();
    renderPortal();
  });
})();
