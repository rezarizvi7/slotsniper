"""Watch any web page: alert when words appear, words disappear, or the page changes."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass

from playwright.async_api import Page, TimeoutError as PWTimeout

from .config import WatchCfg

# Short pages saying this are bot checks, not the page we were asked to watch. We report
# them and back off; we never try to get past them.
_BLOCKED = re.compile(
    r"verify (that )?you are (a )?human|are you a robot|not a robot|unusual traffic|checking your browser"
    r"|enable javascript and cookies to continue|access denied|just a moment", re.IGNORECASE)
_AGO = re.compile(r"\b(\d+|an?)\s*(s|sec|second|m|min|minute|h|hr|hour|d|day)s?\.? ago\b", re.IGNORECASE)


@dataclass
class PageResult:
    met: bool
    detail: str
    alert: str | None = None


async def read_text(page: Page, timeout_s: float = 8) -> str:
    """Visible text, one trimmed line per row, once the page has stopped rendering."""
    try:
        await page.wait_for_load_state("networkidle", timeout=5_000)
    except PWTimeout:
        pass  # chatty pages never go idle
    previous, deadline = None, time.monotonic() + timeout_s
    while True:
        raw = await page.locator("body").inner_text()
        text = "\n".join(line for line in (" ".join(r.split()) for r in raw.splitlines()) if line)
        if (text and text == previous) or time.monotonic() >= deadline:
            break
        previous = text
        await asyncio.sleep(0.7)
    if not text:
        raise RuntimeError("the page came up blank")
    if len(text) < 1500 and _BLOCKED.search(text):
        raise RuntimeError("this site is showing a bot check, so slotsniper can't read it")
    return text


def contains(text: str, phrase: str) -> bool:
    # Whole words only, so "available" doesn't match "unavailable".
    words = r"\s+".join(re.escape(w) for w in phrase.split())
    return bool(re.search(rf"(?<!\w){words}(?!\w)", text, re.IGNORECASE))


def page_lines(text: str) -> list[str]:
    return list(dict.fromkeys(_AGO.sub("a while ago", line) for line in text.splitlines()))


def needs_second_read(w: WatchCfg, text: str, mem: dict) -> bool:
    """Reload before trusting a result that a half-loaded or noisy page could fake."""
    if w.kind == "gone":
        return bool(mem.get("seen")) and not mem.get("met") and not contains(text, w.text)
    if w.kind == "change":
        return "lines" not in mem or set(page_lines(text)) != set(mem["lines"])
    return False


def evaluate(w: WatchCfg, reads: list[str], mem: dict) -> PageResult:
    """Compare the page with what we remember. Updates mem; alerts only on a transition."""
    if w.kind == "change":
        # Only lines in every read count as content: ads, counters and the like differ
        # between loads, so they never make it into the saved copy.
        pages = [page_lines(r) for r in reads]
        stable = [line for line in pages[-1] if all(line in p for p in pages)]
        before = mem.get("lines")
        if before is None:
            mem["lines"] = stable
            return PageResult(False, "Saved how the page looks now. Waiting for it to change.")
        added = [line for line in stable if line not in before]
        removed = [line for line in before if not any(line in p for p in pages)]
        if not added and not removed:
            return PageResult(False, "No change")
        mem["lines"] = stable
        diff = [f"+ {line[:140]}" for line in added[:5]] + [f"- {line[:140]}" for line in removed[:5]]
        return PageResult(True, "The page changed", "The page changed:\n" + "\n".join(diff))

    here = any(contains(r, w.text) for r in reads)
    if w.kind == "appears":
        met = here
        detail = f"“{w.text}” is on the page" if here else f"“{w.text}” isn't on the page yet"
    else:
        # Only "gone" if we saw it first; otherwise a typo would look like a hit.
        mem["seen"] = mem.get("seen", False) or here
        met = mem["seen"] and not here
        if here:
            detail = f"“{w.text}” is still on the page"
        elif met:
            detail = f"“{w.text}” is gone from the page"
        else:
            detail = f"“{w.text}” hasn't been on the page yet. Check the spelling."
    alert = detail if met and not mem.get("met") else None
    mem["met"] = met
    return PageResult(met, detail, alert)
