"""The poll loop: load page -> check session -> extract -> diff -> notify/book -> sleep."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import random
import time
from collections import deque
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page, Playwright

from .book import book, shot
from .config import Config, TargetCfg
from .extract import Slot, VlmExtractor, dom_extract
from .locators import rx
from .notify import Notifier
from .pagewatch import PageResult, evaluate, needs_second_read, read_text
from .state import State

log = logging.getLogger("slotsniper")


class Browsers:
    """One shared headless browser. Each target gets its own context (separate cookies), which
    costs far less memory than a browser each.

    Logins live in state_dir/logins/<target>.json: a human signs in once in a visible window and
    the watcher reuses those cookies. Treat these files like passwords.
    """

    def __init__(self, pw: Playwright, cfg: Config):
        self.pw, self.cfg = pw, cfg
        self.shared: Browser | None = None
        self.lock = asyncio.Lock()
        self.gate = asyncio.Semaphore(2)  # page checks at once, so many links don't swamp a small computer

    def login_file(self, target: TargetCfg) -> Path:
        return self.cfg.browser.state_dir / "logins" / f"{target.name}.json"

    async def _launch(self, headless: bool) -> Browser:
        channel = self.cfg.browser.channel
        try:
            return await self.pw.chromium.launch(channel=channel, headless=headless, timeout=60_000)
        except Exception as e:
            if not channel:
                raise
            # e.g. config says msedge but this is a Mac: use Playwright's own Chromium instead.
            log.warning("couldn't start %s (%s); falling back to bundled Chromium", channel, str(e).splitlines()[0])
            return await self.pw.chromium.launch(headless=headless, timeout=60_000)

    async def open(self, target: TargetCfg, visible: bool = False) -> BrowserContext:
        if visible:
            browser = await self._launch(headless=False)
        else:
            async with self.lock:
                if not (self.shared and self.shared.is_connected()):
                    self.shared = await self._launch(self.cfg.browser.headless)
            browser = self.shared
        b, saved = self.cfg.browser, self.login_file(target)
        return await browser.new_context(
            viewport={"width": b.viewport_width, "height": b.viewport_height},
            storage_state=str(saved) if saved.exists() else None,
        )

    async def save_login(self, ctx: BrowserContext, target: TargetCfg, cookies_only: bool = False) -> None:
        # storage_state() may open a helper tab to read localStorage, which would steal focus
        # from someone typing a password. Reading just the cookies never does.
        state = {"cookies": await ctx.cookies(), "origins": []} if cookies_only else await ctx.storage_state()
        path = self.login_file(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")

    async def close(self, ctx: BrowserContext, target: TargetCfg) -> None:
        try:
            await self.save_login(ctx, target)  # sites refresh cookies as we go; keep the new ones
        except Exception as e:
            log.debug("couldn't save login for %s: %s", target.name, e)
        try:
            await ctx.close()
            if ctx.browser is not self.shared:
                await ctx.browser.close()  # a login window has a browser to itself
        except Exception as e:
            log.debug("closing browser for %s: %s", target.name, e)


async def session_expired(page: Page, target: TargetCfg) -> bool:
    # Being sent to a login page means expired; being asked to watch one doesn't.
    if any(frag in page.url and frag not in target.url for frag in target.session.expired_if_url_contains):
        return True
    if target.session.expired_if_text:
        return bool(rx(target.session.expired_if_text).search(await page.locator("body").inner_text()))
    return False


class TargetWatcher:
    def __init__(self, cfg: Config, target: TargetCfg, notifier: Notifier, vlm: VlmExtractor | None):
        self.cfg, self.t, self.notify, self.vlm = cfg, target, notifier, vlm
        self.state = State(cfg.browser.state_dir / f"{target.name}.json")
        self.failures = 0
        self.warned: set[str] = set()  # one-shot warnings, so a broken portal doesn't spam your phone
        # Live view of the last poll, read by the dashboard.
        self.slots: list[Slot] = []
        self.last_poll: float | None = None
        self.last_error: str | None = None
        self.last_shot: bytes | None = None
        self.session_expired = False
        self.page_result: PageResult | None = None
        self.next_poll: float | None = None
        self.activity: deque[dict] = deque(maxlen=30)  # one line per check, so you can see it working
        self.wake = asyncio.Event()  # set() to poll now instead of waiting out the delay

    async def _warn_once(self, key: str, text: str) -> None:
        if key not in self.warned:
            self.warned.add(key)
            await self.notify.send(f"[{self.t.display}] {text}")

    async def extract(self, page: Page) -> list[Slot]:
        ex = self.t.extractor
        slots = await dom_extract(page, ex) if ex.kind == "dom" else None
        if slots is None and ex.kind == "dom":
            if not (ex.fallback_to_vlm and self.vlm):
                raise RuntimeError("no list of slots found on this page. If it is not a booking page, remove it and watch it for words or changes instead")
            await self._warn_once("dom-broke", "⚠️ DOM selectors matched nothing; falling back to vision model.")
        if slots is None:
            if not self.vlm:
                raise RuntimeError("vision extractor needs Anthropic credentials (ANTHROPIC_API_KEY)")
            slots = await self.vlm.extract(page, ex.vlm_hint)
        else:
            self.warned.discard("dom-broke")
        if self.t.label_matches:
            want = rx(self.t.label_matches)
            slots = [s for s in slots if want.search(s.label)]
        return slots

    def _note(self, text: str, hit: bool = False) -> None:
        self.activity.append({"time": time.time(), "text": text, "hit": hit})

    async def open_page(self, page: Page) -> None:
        resp = await page.goto(self.t.url, wait_until="domcontentloaded", timeout=30_000)
        self.session_expired = await session_expired(page, self.t)
        if resp and resp.status >= 400 and not self.session_expired:
            # Never treat an error page as "the page changed" or "the words are gone".
            why = "refused the visit" if resp.status in (401, 403, 429) else "returned an error"
            raise RuntimeError(f"the site {why} (HTTP {resp.status})")

    async def poll_page(self, page: Page) -> None:
        w = self.t.watch
        about = [self.t.url, w.kind, w.text]  # start fresh if what we're watching was edited
        mem = copy.deepcopy(self.state.page) if self.state.page.get("about") == about else {"about": about}
        reads = [await read_text(page)]
        # A site can redirect to its login page with JavaScript after the first load.
        self.session_expired = await session_expired(page, self.t)
        if not self.session_expired and needs_second_read(w, reads[0], mem):
            await self.open_page(page)
            reads.append(await read_text(page))
            self.session_expired = await session_expired(page, self.t)
        if self.session_expired:
            return
        result = evaluate(w, reads, mem)
        if w.kind == "appears" and result.met:
            try:  # bring the words into the screenshot when we can
                await page.get_by_text(w.text).first.scroll_into_view_if_needed(timeout=1_000)
            except Exception:
                pass
        self.page_result, self.last_shot, self.last_poll = result, await shot(page), time.time()
        self._note(result.detail, hit=result.alert is not None)
        if result.alert:
            await self.notify.send(f"[{self.t.display}] 👀 {result.alert}\n{self.t.url}", self.last_shot)
        self.state.page = mem
        self.state.save()

    async def poll(self, page: Page) -> list[Slot]:
        await self.open_page(page)
        if not self.session_expired and self.t.watch.kind != "slots":
            await self.poll_page(page)
            if not self.session_expired:
                self.warned.discard("session")
                return []
        if self.session_expired:
            self._note("Login needed")
            self.last_shot, self.last_poll = await shot(page), time.time()
            await self._warn_once("session", "🔒 Login needed. Click Log in on the dashboard, "
                                  f"or run: python -m slotsniper login --target {self.t.name}")
            return []
        self.warned.discard("session")

        slots = await self.extract(page)
        self.slots, self.last_shot, self.last_poll = slots, await shot(page), time.time()
        fresh = self.state.newly_open(slots)
        log.info("[%s] %d slots, %d open, %d newly open", self.t.name, len(slots),
                 sum(s.available for s in slots), len(fresh))
        summary = f"{len(slots)} found, {sum(s.available for s in slots)} open"
        self._note(summary + (f", {len(fresh)} just opened" if fresh else ""), hit=bool(fresh))
        for slot in fresh:
            await self.on_open(page, slot)
        self.state.save()
        return slots

    async def on_open(self, page: Page, slot: Slot) -> None:
        act = self.t.action
        msg = f"[{self.t.display}] ✅ {slot.label} just opened ({slot.status})\n{self.t.url}"
        if act.kind != "book" or len(self.state.attempts) >= act.max_bookings:
            await self.notify.send(msg, await shot(page))
            return

        def count_try() -> None:
            self.state.attempts.append(slot.id)
            self.state.save()

        result = await book(page, slot, act, self.t.extractor, count_try)
        if result.ok and not act.dry_run:
            self.state.booked.append(slot.id)
            self.state.save()
        await self.notify.send(f"{msg}\n🤖 Booking: {result.detail}", result.screenshot)

    def next_delay(self) -> float:
        p = self.t.poll
        base = max(p.min_seconds, p.every_seconds + random.uniform(-p.jitter_seconds, p.jitter_seconds))
        return base * min(2 ** self.failures, 16)  # exponential backoff on repeated errors

    async def run(self, browsers: Browsers, once: bool = False) -> None:
        ctx: BrowserContext | None = None
        page: Page | None = None
        try:
            while True:
                try:
                    if ctx is None or not ctx.browser.is_connected():  # first check, or the browser crashed
                        ctx, page = await browsers.open(self.t), None
                    if self.t.watch.kind == "slots":
                        # Slots are a race, so keep the tab ready and don't queue behind page checks.
                        if page is None or page.is_closed():
                            page = await ctx.new_page()
                        await self.poll(page)
                    else:
                        async with browsers.gate:
                            tab = await ctx.new_page()
                            try:
                                await self.poll(tab)
                            finally:
                                await tab.close()
                    self.failures, self.last_error = 0, None
                except Exception as e:
                    self.failures += 1
                    self.last_error = str(e).splitlines()[0][:300]
                    self._note(f"Check failed: {self.last_error}")
                    log.warning("[%s] poll failed (%d in a row): %s", self.t.name, self.failures, e)
                    if self.failures == 3:
                        await self.notify.send(f"[{self.t.display}] ❌ 3 polls failed in a row; backing off. Last error: {e}")
                if once:
                    return
                delay = self.next_delay()
                self.next_poll = time.time() + delay
                try:
                    await asyncio.wait_for(self.wake.wait(), delay)
                except asyncio.TimeoutError:  # not the builtin TimeoutError before Python 3.11
                    pass
                self.next_poll = None
                self.wake.clear()
        finally:
            if ctx:
                await browsers.close(ctx, self.t)


def make_vlm(cfg: Config) -> VlmExtractor | None:
    needed = any(t.extractor.kind == "vlm" or t.extractor.fallback_to_vlm for t in cfg.targets)
    if not needed:
        return None
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        log.info("vision fallback off: set ANTHROPIC_API_KEY (e.g. in .env) to enable it")
        return None
    try:
        return VlmExtractor(cfg.vlm)
    except Exception as e:  # no credentials configured
        log.info("vision extractor disabled: %s", e)
        return None


def select(cfg: Config, name: str | None) -> list[TargetCfg]:
    targets = [t for t in cfg.targets if name is None or t.name == name]
    if not targets:
        raise SystemExit(f"no target named {name!r}; have: {', '.join(t.name for t in cfg.targets)}")
    return targets
