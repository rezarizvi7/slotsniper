"""Local web dashboard: start/stop watchers, see live slots, alerts and screenshots, edit settings.

Binds to 127.0.0.1 only. It can trigger real bookings, so it must not be reachable from the network.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from aiohttp import web
from playwright.async_api import BrowserContext, async_playwright
from pydantic import ValidationError

from .config import Config, PollCfg, TargetCfg, WatchCfg, load
from .extract import slug
from .notify import Notifier
from .watcher import Browsers, TargetWatcher, make_vlm

log = logging.getLogger("slotsniper.dashboard")
PAGE = Path(__file__).parent / "web" / "index.html"
MIN_ADDED = 30  # seconds between checks, at least, for links added from the dashboard


class Dashboard:
    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.cfg: Config = load(config_path)
        self.notifier = Notifier(self.cfg.notify)
        self.vlm = make_vlm(self.cfg)
        self.browsers: Browsers | None = None
        self.watchers: dict[str, TargetWatcher] = {}  # kept after stop so the last results stay visible
        self.tasks: dict[str, asyncio.Task] = {}
        self.login_windows: dict[str, BrowserContext] = {}
        self.resume_after_login: set[str] = set()
        self.login_watchers: set[asyncio.Task] = set()  # keeps the tasks from being garbage collected

    def target(self, name: str) -> TargetCfg:
        for t in self.cfg.targets:
            if t.name == name:
                return t
        raise web.HTTPNotFound(text=f"no target {name!r}")

    # ---- lifecycle -------------------------------------------------------

    async def start(self, name: str) -> None:
        if name in self.tasks or name in self.login_windows:
            return
        w = TargetWatcher(self.cfg, self.target(name), self.notifier, self.vlm)
        self.watchers[name] = w
        self.tasks[name] = asyncio.create_task(w.run(self.browsers))

    async def stop(self, name: str) -> None:
        task = self.tasks.get(name)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self.tasks.get(name) is task:
                del self.tasks[name]

    async def open_login(self, name: str) -> None:
        # A visible browser for the human to sign in with (SSO, Duo, whatever). Only the
        # resulting cookies are kept, and the watcher picks them up when it restarts.
        if name in self.login_windows:
            return
        t = self.target(name)
        was_running = name in self.tasks
        await self.stop(name)  # so it can't save its old cookies over the new ones
        try:
            ctx = await self.browsers.open(t, visible=True)
        except Exception:
            if was_running:
                await self.start(name)
            raise
        self.login_windows[name] = ctx
        if was_running:
            self.resume_after_login.add(name)
        page = await ctx.new_page()
        task = asyncio.create_task(self._watch_login(name, ctx))
        self.login_watchers.add(task)
        task.add_done_callback(self.login_watchers.discard)
        try:
            await page.goto(t.url)
        except Exception as e:  # leave the window open; they can retry from its address bar
            log.warning("[%s] login page didn't load: %s", name, e)

    async def _watch_login(self, name: str, ctx: BrowserContext) -> None:
        # Save as they go, so closing the window works as well as clicking "I'm logged in".
        try:
            while ctx.pages and self.login_windows.get(name) is ctx:
                await self.browsers.save_login(ctx, self.target(name), cookies_only=True)
                await asyncio.sleep(1)
        except Exception as e:
            log.debug("login window for %s closed: %s", name, e)
        if self.login_windows.get(name) is ctx:
            await self.finish_login(name)

    async def finish_login(self, name: str) -> None:
        ctx = self.login_windows.pop(name, None)
        if ctx:
            await self.browsers.close(ctx, self.target(name))
        if name in self.resume_after_login:
            self.resume_after_login.discard(name)
            await self.start(name)

    def add(self, s: dict) -> str:
        url = clean_url(s.get("url"))
        title = str(s.get("title") or "").strip() or (urlsplit(url).hostname or url).removeprefix("www.")
        base, taken, n = slug(title)[:40], {t.name for t in self.cfg.targets}, 1
        name = base
        while name in taken:
            n += 1
            name = f"{base}-{n}"
        poll = PollCfg(every_seconds=max(float(s.get("every_seconds") or 60), MIN_ADDED), min_seconds=MIN_ADDED)
        watch = WatchCfg(kind=s.get("watch") or "change", text=str(s.get("text") or "").strip())
        self.cfg.targets.append(TargetCfg(name=name, title=title, url=url, poll=poll, watch=watch))
        self.save_config()
        return name

    async def remove(self, name: str) -> None:
        t = self.target(name)
        self.resume_after_login.discard(name)
        await self.finish_login(name)
        await self.stop(name)
        self.cfg.targets = [x for x in self.cfg.targets if x.name != name]
        self.save_config()
        self.watchers.pop(name, None)
        # Forget its login and what it saw, so adding the same link again starts fresh.
        self.browsers.login_file(t).unlink(missing_ok=True)
        (self.cfg.browser.state_dir / f"{name}.json").unlink(missing_ok=True)

    # ---- views -----------------------------------------------------------

    def target_status(self, t: TargetCfg) -> dict:
        w = self.watchers.get(t.name)
        running = t.name in self.tasks
        if t.name in self.login_windows:
            status = "logging in"
        elif not running:
            status = "stopped"
        elif w and w.session_expired:
            status = "login needed"
        elif w and w.last_error:
            status = "error"
        elif w and w.last_poll is None:
            status = "starting"
        else:
            status = "watching"
        return {
            "name": t.name,
            "title": t.display,
            "url": t.url,
            "watch": t.watch.model_dump(),
            "result": {"met": w.page_result.met, "detail": w.page_result.detail} if w and w.page_result else None,
            "activity": list(reversed(w.activity)) if w else [],
            "next_poll": w.next_poll if w and running else None,
            "status": status,
            "running": running,
            "error": w.last_error if w and running else None,
            "last_poll": w.last_poll if w else None,
            "has_shot": bool(w and w.last_shot),
            "booked": w.state.booked if w else [],
            "attempts": len(w.state.attempts) if w else 0,
            "slots": [{"id": s.id, "label": s.label, "status": s.status, "available": s.available, "source": s.source}
                      for s in (w.slots if w else [])],
            "settings": {
                "url": t.url,
                "every_seconds": t.poll.every_seconds,
                "label_matches": t.label_matches or "",
                "action": t.action.kind,
                "dry_run": t.action.dry_run,
                "max_bookings": t.action.max_bookings,
            },
        }

    def status(self) -> dict:
        return {
            "targets": [self.target_status(t) for t in self.cfg.targets],
            "channels": self.notifier.channels,
            "vision": self.vlm is not None,
            "alerts": list(reversed(self.notifier.history))[:50],
        }

    def save_settings(self, name: str, s: dict) -> None:
        t = self.target(name)
        updated = t.model_copy(deep=True)
        updated.url = clean_url(s.get("url") or t.url)
        if t.watch.kind != "slots":
            updated.watch = WatchCfg(kind=s.get("watch") or t.watch.kind, text=str(s.get("text") or "").strip())
        updated.poll.every_seconds = max(float(s.get("every_seconds") or t.poll.every_seconds), t.poll.min_seconds)
        updated.label_matches = (s.get("label_matches") or "").strip() or None
        updated.action.kind = "book" if s.get("action") == "book" else "notify"
        updated.action.dry_run = bool(s.get("dry_run", True))
        updated.action.max_bookings = max(1, int(s.get("max_bookings") or 1))
        TargetCfg.model_validate(updated.model_dump())  # reject anything the schema wouldn't load
        self.cfg.targets = [updated if x.name == name else x for x in self.cfg.targets]
        self.save_config()

    def save_config(self) -> None:
        data = self.cfg.model_dump(mode="json", exclude_defaults=True)
        self.config_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def clean_url(value) -> str:
    url = str(value or "").strip()
    return url if "://" in url else f"https://{url}"


def friendly(e: Exception) -> str:
    # Pydantic's own message is for programmers; show just the part we wrote.
    if isinstance(e, ValidationError):
        return e.errors()[0]["msg"].removeprefix("Value error, ")
    return str(e)


def build_app(d: Dashboard) -> web.Application:
    routes = web.RouteTableDef()

    @routes.get("/")
    async def index(_):
        return web.FileResponse(PAGE)

    @routes.get("/api/status")
    async def status(_):
        return web.json_response(d.status())

    @routes.post("/api/targets")
    async def add(req):
        try:
            name = d.add(await req.json())
        except (ValueError, TypeError) as e:
            return web.json_response({"ok": False, "error": friendly(e)}, status=400)
        await d.start(name)
        return web.json_response({"ok": True, "name": name})

    @routes.post("/api/targets/{name}/remove")
    async def remove(req):
        await d.remove(req.match_info["name"])
        return web.json_response({"ok": True})

    @routes.post("/api/targets/{name}/start")
    async def start(req):
        await d.start(req.match_info["name"])
        return web.json_response({"ok": True})

    @routes.post("/api/targets/{name}/stop")
    async def stop(req):
        await d.stop(req.match_info["name"])
        return web.json_response({"ok": True})

    @routes.post("/api/targets/{name}/login")
    async def login(req):
        try:
            await d.open_login(req.match_info["name"])
        except Exception as e:
            return web.json_response({"ok": False, "error": str(e).splitlines()[0]}, status=500)
        return web.json_response({"ok": True})

    @routes.post("/api/targets/{name}/login-done")
    async def login_done(req):
        await d.finish_login(req.match_info["name"])
        return web.json_response({"ok": True})

    @routes.post("/api/targets/{name}/check")
    async def check(req):
        w = d.watchers.get(req.match_info["name"])
        if w and req.match_info["name"] in d.tasks:
            w.wake.set()
        return web.json_response({"ok": True})

    @routes.post("/api/targets/{name}/settings")
    async def settings(req):
        name = req.match_info["name"]
        try:
            d.save_settings(name, await req.json())
        except (ValueError, TypeError) as e:
            return web.json_response({"ok": False, "error": friendly(e)}, status=400)
        if name in d.tasks:  # restart so the new settings take effect
            await d.stop(name)
            await d.start(name)
        return web.json_response({"ok": True})

    @routes.post("/api/test-alert")
    async def test_alert(_):
        await d.notifier.send("slotsniper test notification 👋")
        return web.json_response({"ok": True})

    @routes.get("/api/targets/{name}/screenshot")
    async def screenshot(req):
        w = d.watchers.get(req.match_info["name"])
        if not (w and w.last_shot):
            raise web.HTTPNotFound()
        return web.Response(body=w.last_shot, content_type="image/png", headers={"Cache-Control": "no-store"})

    @web.middleware
    async def same_origin_only(req, handler):
        # Blocks other websites in your browser from POSTing "book now" to the dashboard.
        if req.method == "POST" and req.headers.get("Origin") not in (None, f"http://{req.host}"):
            raise web.HTTPForbidden()
        return await handler(req)

    app = web.Application(middlewares=[same_origin_only])
    app.add_routes(routes)
    return app


async def serve(config_path: Path, port: int, open_browser: bool, start_all: bool) -> None:
    d = Dashboard(config_path)
    async with async_playwright() as pw:
        d.browsers = Browsers(pw, d.cfg)
        runner = web.AppRunner(build_app(d), access_log=None)  # the UI polls every 1.5s; don't spam the console
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        url = f"http://127.0.0.1:{port}/"
        print(f"slotsniper dashboard running at {url}  (Ctrl+C to stop)", flush=True)
        if start_all:
            for t in d.cfg.targets:
                await d.start(t.name)
        if open_browser and not os.environ.get("SLOTSNIPER_NO_BROWSER"):
            import webbrowser
            webbrowser.open(url)
        try:
            await asyncio.Event().wait()
        finally:
            for name in list(d.tasks):
                await d.stop(name)
            for name in list(d.login_windows):
                await d.finish_login(name)
            await runner.cleanup()
            await d.notifier.close()
