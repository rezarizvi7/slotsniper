// Live-demo backend: answers the dashboard's /api/* calls inside the browser, so the real
// dashboard page (slotsniper/web/index.html) runs with no server. It mirrors:
//   mock_portal/server.py  -> the pretend laundry portal (machines flip between "In use" and "Available")
//   slotsniper/watcher.py  -> poll loop: extract -> diff (alert on closed->open only) -> notify / book
//   slotsniper/book.py     -> practice mode vs. a real "Reserve" click with a confirmation check
// demo/build.py inlines this file into demo/index.html.
(() => {
  // ---------------- pretend portal (mock_portal/server.py) ----------------
  const MACHINES = {};
  for (const [kind, n] of [["Washer", 4], ["Dryer", 3]])
    for (let i = 1; i <= n; i++) MACHINES[`${kind} ${i}`] = "In use · 30 min left";
  const pick = (a) => a[Math.floor(Math.random() * a.length)];
  function flip() {
    const busy = Object.keys(MACHINES).filter((k) => MACHINES[k].startsWith("In use"));
    const free = Object.keys(MACHINES).filter((k) => MACHINES[k] === "Available");
    if (busy.length) MACHINES[pick(busy)] = "Available";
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

  // ---------------- watcher (slotsniper/watcher.py) ----------------
  const now = () => Date.now() / 1000;
  const alerts = [];
  const notify = (text) => alerts.push({ time: now(), text });
  const T = {
    name: "laundry-west",
    url: "https://washlife.example.edu/west-hall",
    running: false, startedAt: 0, lastPoll: null, timer: null,
    slots: [], open: {}, booked: [],
    settings: { every_seconds: 3, label_matches: "(?i)washer", action: "book", dry_run: true, max_bookings: 1 },
  };
  const rx = (s) => s.startsWith("(?i)") ? new RegExp(s.slice(4), "i") : new RegExp(s);

  function poll() {
    const s = T.settings;
    let slots = Object.entries(MACHINES).map(([name, status]) => ({
      id: name, label: name, status: `${name} ${status} Reserve`, available: status === "Available", source: "dom",
    }));
    if (s.label_matches) slots = slots.filter((x) => rx(s.label_matches).test(x.label));
    const fresh = slots.filter((x) => x.available && !T.open[x.id]);          // State.newly_open
    T.open = Object.fromEntries(slots.map((x) => [x.id, x.available]));
    T.slots = slots; T.lastPoll = now();
    for (const slot of fresh) {                                                // TargetWatcher.on_open
      const msg = `[${T.name}] ✅ ${slot.label} just opened (${slot.status})\n${T.url}`;
      if (s.action !== "book" || T.booked.length >= s.max_bookings) { notify(msg); continue; }
      let detail;
      if (s.dry_run) detail = `Practice mode: would have clicked “Reserve” for ${slot.label}`;
      else if (reserve(slot.label, "bot")) { T.booked.push(slot.id); detail = "Booked! The site confirmed it."; }
      else detail = "book control is disabled (someone beat us to it?)";
      notify(`${msg}\n🤖 Booking: ${detail}`);
    }
  }
  function schedule() {
    clearTimeout(T.timer);
    if (!T.running) return;
    const jitter = (Math.random() * 2 - 1) * 1;                                // next_delay with jitter
    T.timer = setTimeout(() => { poll(); schedule(); }, Math.max(2, T.settings.every_seconds + jitter) * 1000);
  }

  // ---------------- dashboard API (slotsniper/dashboard.py) ----------------
  function status() {
    const st = !T.running ? "stopped" : (T.lastPoll === null ? "starting" : "watching");
    return {
      channels: ["console"], vision: false,
      alerts: [...alerts].reverse().slice(0, 50),
      targets: [{
        name: T.name, url: T.url, status: st, running: T.running, error: null,
        last_poll: T.lastPoll, has_shot: false, booked: T.booked,
        slots: T.slots, settings: { url: T.url, ...T.settings },
      }],
    };
  }
  const json = (body, code = 200) => new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });
  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    if (!u.startsWith("/api/")) return realFetch(url, opts);
    await new Promise((r) => setTimeout(r, 60));
    if (u === "/api/status") return json(status());
    if (u === "/api/test-alert") { notify("slotsniper test notification 👋"); return json({ ok: true }); }
    const m = u.match(/^\/api\/targets\/[^/]+\/([a-z-]+)/);
    switch (m && m[1]) {
      case "start":
        T.running = true; T.lastPoll = null; T.open = {};
        // the portal is a slow SPA: first poll lands after it renders
        T.timer = setTimeout(() => { poll(); schedule(); }, 900 + Math.random() * 600);
        return json({ ok: true });
      case "stop": T.running = false; clearTimeout(T.timer); T.slots = []; return json({ ok: true });
      case "check": if (T.running) { poll(); schedule(); } return json({ ok: true });
      case "settings": {
        const b = JSON.parse(opts.body || "{}");
        if (b.label_matches) { try { rx(b.label_matches); } catch { return json({ ok: false, error: "That slot filter isn't a valid pattern." }, 400); } }
        Object.assign(T.settings, {
          every_seconds: Math.max(2, Number(b.every_seconds) || 3),
          label_matches: (b.label_matches || "").trim(),
          action: b.action === "book" ? "book" : "notify",
          dry_run: !!b.dry_run, max_bookings: Math.max(1, Number(b.max_bookings) || 1),
        });
        if (T.running) { T.open = {}; poll(); schedule(); }
        return json({ ok: true });
      }
      default: return json({ ok: false, error: "Not available in the live demo" }, 404);
    }
  };

  // ---------------- pretend-portal panel ----------------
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
      btn.title = "Take it before the bot does";
      btn.onclick = () => reserve(name, "human");
      ul.append(li);
    }
  }
  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("free-one").onclick = () => {
      const busy = Object.keys(MACHINES).filter((k) => MACHINES[k].startsWith("In use"));
      if (busy.length) { MACHINES[pick(busy)] = "Available"; renderPortal(); }
    };
    const url = document.querySelector('#settings-form input[name="url"]');
    url.readOnly = true;
    url.title = "The live demo can only watch the pretend portal. Download slotsniper to watch your real school site.";
    renderPortal();
  });
})();
