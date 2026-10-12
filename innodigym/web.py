"""The workout page, served to this Mac only.

The page is a view of the running session plus a few buttons. Buttons become the same console
lines the keyboard would type. There is no action that loads the machine.
"""

import asyncio
import json
import pathlib
import secrets

from aiohttp import web

from .workout import PICTURES, SOUNDS, Console

STATIC = pathlib.Path(__file__).resolve().parent / "static"


def line_for(action, value, phase: str | None, dry_run: bool, asking: str | None = None) -> str | None:
    """Translate a page action into a console line, or None if it is not allowed right now.

    `asking` is what the session is waiting to be told: "weight" or "reps".
    """
    whole = isinstance(value, int) and not isinstance(value, bool)
    if action == "weight" and whole and 2 <= value <= 75:
        return f"kg {value}"
    if action == "correct_reps" and whole and 0 <= value <= 200:
        return f"reps {value}"
    if action == "skip_exercise":
        return "s"
    if action == "end_set" and phase in ("ready", "rest", "paused"):
        return "e"  # logs the set with the reps so far; the machine is unloaded in all three
    if action == "skip_rest":
        return "rest"
    if action == "quit":
        return "q"
    if action == "choose" and phase == "choose" and value in ("a", "b", "c", "none"):
        return "" if value == "none" else value
    if action == "answer" and phase == "ask" and whole and 0 <= value <= (200 if asking == "reps" else 75):
        return str(value)
    if action == "start_timer" and phase in ("timed_ready", "rest"):
        return "start"  # starts the clock for a round off the machine; ignored by a machine set
    if action == "button" and dry_run:
        return "button"  # presses the simulated handle button; the real machine has no such action
    if action == "pick" and phase == "gallery" and whole and 0 <= value < 100:
        return f"pick {value}"  # the demo: try this exercise
    if action == "back" and phase == "demo_ready":
        return "back"  # the demo: back to all the exercises; never while the machine is loaded
    return None


class WebApp:
    def __init__(self, console: Console, dry_run: bool, port: int, page: str = "index.html"):
        self.console, self.dry_run, self.port, self.page = console, dry_run, port, page
        self.token = secrets.token_urlsafe(16)
        self._payload = "{}"
        self._phase: str | None = None
        self._asking: str | None = None
        self._listeners: set[asyncio.Event] = set()
        self._closing = False
        self._runner: web.AppRunner | None = None

    def publish(self, state: dict) -> None:
        self._payload = json.dumps(state)
        self._phase = state.get("phase")
        self._asking = (state.get("prompt") or {}).get("kind")
        for changed in self._listeners:
            changed.set()

    def _authorized(self, request: web.Request) -> bool:
        """Only this page may talk to us: right host, no foreign origin, and this run's token."""
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if request.headers.get("Host") not in hosts:
            return False
        origin = request.headers.get("Origin")
        if origin and origin not in {f"http://{host}" for host in hosts}:
            return False
        return secrets.compare_digest(request.query.get("t", ""), self.token)

    async def _index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / self.page, headers={"Cache-Control": "no-store"})

    async def _events(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            raise web.HTTPForbidden()
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
        await response.prepare(request)
        changed = asyncio.Event()
        changed.set()  # send the current state straight away
        self._listeners.add(changed)
        try:
            while not self._closing:
                try:
                    await asyncio.wait_for(changed.wait(), 15)
                except asyncio.TimeoutError:
                    await response.write(b": keep-alive\n\n")
                    continue
                changed.clear()
                await response.write(f"data: {self._payload}\n\n".encode())
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self._listeners.discard(changed)
        return response

    async def _command(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            raise web.HTTPForbidden()
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest()
        line = (line_for(data.get("action"), data.get("value"), self._phase, self.dry_run, self._asking)
                if isinstance(data, dict) else None)
        if line is None:
            raise web.HTTPBadRequest(text="not allowed")
        self.console.feed(line)
        return web.json_response({"ok": True})

    def application(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/events", self._events)
        app.router.add_post("/command", self._command)
        app.router.add_static("/static/", STATIC)
        app.router.add_static("/pictures/", PICTURES)
        app.router.add_static("/sounds/", SOUNDS)
        return app

    async def start(self) -> str:
        self._runner = web.AppRunner(self.application(), access_log=None)
        await self._runner.setup()
        try:
            site = web.TCPSite(self._runner, "127.0.0.1", self.port)
            await site.start()
        except OSError:  # port in use: let the system pick one
            site = web.TCPSite(self._runner, "127.0.0.1", 0)
            await site.start()
            self.port = site._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    async def stop(self) -> None:
        await asyncio.sleep(3.0)  # let the final state reach the page, even through a refresh
        self._closing = True
        for changed in self._listeners:
            changed.set()
        await asyncio.sleep(0.1)
        if self._runner:
            await self._runner.cleanup()
