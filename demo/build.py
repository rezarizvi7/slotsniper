"""Build demo/index.html: the real dashboard page + an in-browser backend (demo/demo.js).

    python demo/build.py

Re-run after changing slotsniper/web/index.html so the live demo stays in sync. The live demo is
a separate copy, so publish the new demo/index.html to it as well.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
page = (ROOT / "slotsniper/web/index.html").read_text(encoding="utf-8")
shim = (ROOT / "demo/demo.js").read_text(encoding="utf-8")

CSS = """
  .demo-bar { background: var(--info-soft); color: var(--info); padding: 9px 24px; font-size: 13px; text-align: center; }
  .demo-bar a { font-weight: 600; }
  /* Not in the demo: logins, the check speed (always fast here), and opening pretend links. */
  .btn.login, .field:has([name=every]) { display: none; }
  .url { pointer-events: none; }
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
  .portal .actions { margin-bottom: 12px; }
  #practice-pages { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr)); gap: 18px; }
  .practice-page { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
  .practice-page label { font-weight: 600; }
  .practice-page code { color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
  .practice-page textarea { font: inherit; color: inherit; width: 100%; padding: 8px 10px; resize: vertical;
    border: 1px solid var(--border); border-radius: 8px; background: var(--bg); }
  .practice-page .actions { margin: 4px 0 0; }
"""

BAR = """<div class="demo-bar">Live demo: this is the real dashboard, watching pretend websites in your browser. Nothing real gets booked.
It checks every few seconds, faster than the real app. <a href="https://github.com/rezarizvi7/slotsniper" target="_blank" rel="noopener">Get slotsniper on GitHub</a> to watch real links.</div>
"""

PAGES = """<section class="panel portal">
      <h2>Try it: change a page</h2>
      <p>slotsniper is already watching the concert page. Click <b>Put tickets on sale</b> or edit the text, and an
         alert appears within a few seconds. Click <b>Watch this page</b> to fill in the form above with another link.</p>
      <div id="practice-pages"></div>
    </section>
    """

PORTAL = """
    <section class="panel portal">
      <h2>Pretend booking site · WashLife West Hall</h2>
      <p>slotsniper is watching the washers. Machines free up every few seconds. Click <b>Reserve</b> to beat slotsniper to one.</p>
      <div class="actions"><button class="btn" id="free-one">Free one up now</button><button class="btn" id="use-laundry">Watch this page</button></div>
      <ul id="portal-list"></ul>
    </section>"""


def swap(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"dashboard layout changed; update build.py (looking for {old!r})"
    return text.replace(old, new)


# The page that hosts the demo has its own light/dark switch, which sets data-theme.
dark = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}\s*\}", page, re.S)
assert dark, "dark colors moved; update build.py"
tokens = dark.group(1).rstrip() + " color-scheme: dark;\n    "
themes = (f'@media (prefers-color-scheme: dark) {{\n    :root:not([data-theme="light"]) {{{tokens}}}\n  }}\n'
          f'  :root[data-theme="dark"] {{{tokens}}}')

targets = '<section class="stack" id="targets"><div class="panel card empty">Loading…</div></section>'
out = swap(page, dark.group(0), themes)
out = swap(out, "<title>slotsniper</title>", "<title>slotsniper · live demo</title>")
out = swap(out, "</style>", CSS + "</style>")
out = swap(out, "</header>\n", "</header>\n" + BAR)
out = swap(out, targets, PAGES + targets + PORTAL)
out = swap(out, 'placeholder="https://example.com/page"', 'placeholder="https://classes.example.edu/cs-101"')
out = swap(out, "<script>\nconst $", f"<script>\n{shim}</script>\n<script>\nconst $")
(ROOT / "demo/index.html").write_text(out, encoding="utf-8")
print("wrote demo/index.html")
