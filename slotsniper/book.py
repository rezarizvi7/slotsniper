"""Click the book/reserve control for a slot and verify the portal confirmed it."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from playwright.async_api import Error as PWError, Page

from .config import ActionCfg, ExtractorCfg
from .extract import Slot
from .locators import first_matching, read_field, resolve, rx


# "Sorry, already booked" and "unsuccessful" contain the right words but mean the opposite.
_REJECTED = re.compile(r"\b(sorry|not|no longer|already|cannot|unable|unsuccessful\w*|unconfirmed|taken"
                       r"|errors?|fail(s|ed|ure)?)\b|n['’]t\b", re.IGNORECASE)


@dataclass
class BookResult:
    ok: bool
    detail: str
    screenshot: bytes | None = None


async def shot(page: Page) -> bytes | None:
    try:
        return await page.screenshot(timeout=10_000)
    except PWError:
        return None  # a slow computer must not lose a result, an alert or a booking over a picture


async def _find_item(page: Page, slot: Slot, ex: ExtractorCfg):
    # Re-find by label, not index: SPAs re-render and reorder between extract and click.
    items = resolve(page, slot.items_spec)
    for i in range(await items.count()):
        item = items.nth(i)
        if (await read_field(item, ex.label)) == slot.label:
            return item
    return None


async def _confirm_lines(page: Page, want: re.Pattern[str], items_spec: str | None) -> set[str]:
    """Lines that read like a confirmation, leaving out the slots' own statuses.

    "Booked" on a slot could be someone else's booking, so it never proves ours worked.
    """
    items = await resolve(page, items_spec).all_inner_texts() if items_spec else []
    items = [t for t in (" ".join(i.split()) for i in items) if t]
    lines = {" ".join(r.split()) for r in (await page.locator("body").inner_text()).splitlines()}
    return {line for line in lines if want.search(line) and not _REJECTED.search(line)
            and not any(line in i or i in line for i in items)}


async def _confirmed(page: Page, want: re.Pattern[str], items_spec: str | None, before: set[str],
                     timeout_s: float = 10) -> bool:
    """True once a confirmation that wasn't there before the click shows up in two reads in a row."""
    previous: set[str] = set()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            fresh = await _confirm_lines(page, want, items_spec) - before
        except PWError:
            fresh = set()  # the click is loading a new page
        if fresh & previous:
            return True
        previous = fresh
        await asyncio.sleep(0.3)
    return False


async def book(page: Page, slot: Slot, act: ActionCfg, ex: ExtractorCfg,
               on_click: Callable[[], None]) -> BookResult:
    """on_click runs right before a real click, so the try is counted even if we crash after it."""
    want = rx(act.confirm_text)
    if slot.source == "dom":
        item = await _find_item(page, slot, ex)
        if item is None:
            return BookResult(False, "slot vanished before we could click it")
        found = await first_matching(item, act.button, wait_ms=2_000)
        if not found:
            return BookResult(False, "no book/reserve control on the slot")
        button = found[1].first
        if not await button.is_enabled():
            return BookResult(False, "book control is disabled (someone beat us to it?)")
        if act.dry_run:
            text = " ".join((await button.inner_text()).split()) or "book"
            return BookResult(True, f"Practice mode: would have clicked “{text}” for {slot.label}", await shot(page))
        before = await _confirm_lines(page, want, slot.items_spec)
        on_click()
        click = button.click()
    else:
        if not slot.click_xy:
            return BookResult(False, "vision model found no book control for this slot")
        if act.dry_run:
            return BookResult(True, f"Practice mode: would have clicked the book button for {slot.label}",
                              await shot(page))
        before = await _confirm_lines(page, want, None)
        on_click()
        click = page.mouse.click(*slot.click_xy)

    try:
        await click
    except PWError:
        pass  # it may still have gone through, so look for a confirmation either way
    ok = await _confirmed(page, want, slot.items_spec, before)
    return BookResult(ok, "Booked! The site confirmed it." if ok else
                      "Tried to book, but the site didn't clearly confirm it. Check it yourself. This try counts "
                      "toward your booking limit. To allow another, raise the limit in Settings.",
                      await shot(page))
