"""Build demo/index.html: the real dashboard page + an in-browser backend (demo/demo.js).

    python demo/build.py

Re-run after changing slotsniper/web/index.html so the live demo stays in sync.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
page = (ROOT / "slotsniper/web/index.html").read_text(encoding="utf-8")
shim = (ROOT / "demo/demo.js").read_text(encoding="utf-8")

CSS = """
  .demo-bar { background: var(--info-soft); color: var(--info); padding: 9px 24px; font-size: 13px; text-align: center; }
  .demo-bar a { font-weight: 600; }
  .btn.login { display: none; }
  .portal { padding: 18px; }
  .portal h2 { font-size: 15px; margin: 0 0 2px; }
  .portal p { margin: 0 0 12px; color: var(--muted); font-size: 12.5px; }
  .portal ul { list-style: none; margin: 0; padding: 0; }
  .portal li { display: flex; gap: 12px; align-items: center; padding: 8px 0; border-top: 1px solid var(--border); font-size: 13px; }
  .portal li b { width: 76px; }
  .portal li span { flex: 1; color: var(--muted); }
  .portal li.free span { color: var(--accent-text); font-weight: 600; }
  .portal li.mine span { color: var(--info); font-weight: 600; }
  .portal li .btn { padding: 4px 10px; font-size: 12.5px; }
"""

BAR = """<div class="demo-bar">Live demo: this runs in your browser against a pretend laundry portal (below).
Nothing real gets booked. <a href="https://github.com/rezarizvi7/slotsniper">Get slotsniper on GitHub</a> to watch your real school site.</div>
"""

PORTAL = """
    <section class="panel portal">
      <h2>Pretend portal · WashLife West Hall</h2>
      <p>This is the site slotsniper is watching. Machines free up every few seconds.
         Click <b>Reserve</b> to race the bot, or <button class="btn" id="free-one" style="padding:2px 8px;font-size:12px">Free one up now</button></p>
      <ul id="portal-list"></ul>
    </section>"""

targets = '<section class="stack" id="targets"><div class="panel card empty">Loading…</div></section>'
assert targets in page and "<script>\nconst $" in page and "</header>" in page, "dashboard layout changed; update build.py"

out = (page
       .replace("<title>slotsniper</title>", "<title>slotsniper · live demo</title>")
       .replace("</style>", CSS + "</style>", 1)
       .replace("</header>\n", "</header>\n" + BAR, 1)
       .replace(targets, f'<div class="stack">\n    {targets}{PORTAL}\n  </div>', 1)
       .replace("<script>\nconst $", f"<script>\n{shim}</script>\n<script>\nconst $", 1))
(ROOT / "demo/index.html").write_text(out, encoding="utf-8")
print("wrote demo/index.html")
