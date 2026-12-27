"""An aiohttp stand-in for the projector's web server."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from urllib.parse import parse_qs

from aiohttp import web

FIXTURES = Path(__file__).parent / "fixtures"

FRAMESET = (
    "<html><head><title>DELL 7609WU Web Management</title></head>"
    "<frameset></frameset></html>"
)
LOGIN = (
    '<form action="/tgi/login.tgi">'
    '<input TYPE="hidden" NAME="Challenge" VALUE="{challenge}">'
    "</form>"
)
BUSY = "<html><body>System busy, please try again later.</body></html>"
PLEASE_WAIT = "<html><body>Please wait...</body></html>"


def render_form(fields: dict[str, str]) -> str:
    """A small status form with the same controls the client reads and posts."""
    parts = ["<html><form>"]
    for name in (
        "PJSTATE",
        "DSP_SOURCE",
        "ERRORSTA",
        "PJSTATE2",
        "LAMPHR",
        "Bright",
        "Contrast",
        "Volume",
    ):
        parts.append(
            f'<input type="hidden" name="{name}" value="{fields.get(name, "")}">'
        )
    parts.append(
        '<select name="PrjSRC"><option value="0" selected>Select</option>'
        '<option value="118">DisplayPort</option></select>'
    )
    for value in ("28", "27"):
        checked = " checked" if fields.get("ecoMode") == value else ""
        parts.append(f'<input type="radio" name="ecoMode" value="{value}"{checked}>')
    for name, label in (
        ("PowerOn", "Power ON "),
        ("PowerOff", "Power OFF "),
        ("btnVol", "Submit"),
        ("btnBright", "Submit "),
        ("btnSource", "Submit "),
    ):
        parts.append(f'<input type="submit" name="{name}" value="{label}">')
    parts.append("</form></html>")
    return "".join(parts)


class FakeProjector:
    """Serves fixtures or a mutable form and records every request."""

    def __init__(self, *, password: str | None = None) -> None:
        self.password = password
        self.challenge = "nonce"
        self.home = (FIXTURES / "home_standby.htm").read_text(encoding="utf-8")
        self.status = (FIXTURES / "status_standby.htm").read_text(encoding="utf-8")
        self.fields: dict[str, str] | None = None
        self.log: list[tuple[str, str]] = []
        self.posts: list[str] = []
        self.delay = 0.0
        self.hang_posts = False
        self.fail_reads = False
        self.stall_next = False
        self.post_reply: str | None = None
        self._authed: set[str] = set()

    def app(self) -> web.Application:
        application = web.Application()
        application.router.add_route("*", "/{path:.*}", self._handle)
        return application

    async def start(self) -> tuple[web.AppRunner, int]:
        runner = web.AppRunner(self.app(), shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        return runner, port

    def _cookie(self, request: web.Request) -> str | None:
        header = request.headers.get("Cookie", "")
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "ATOP" and value:
                return value
        return None

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        path = "/" + request.match_info["path"]
        self.log.append((request.method, path))
        if self.stall_next:
            self.stall_next = False
            await asyncio.sleep(5)
        if self.fail_reads and request.method == "GET" and path != "/":
            await asyncio.sleep(30)
        if request.method == "POST" and self.hang_posts:
            await asyncio.sleep(5)
        if self.delay:
            await asyncio.sleep(self.delay)

        if path == "/":
            response = web.Response(text=FRAMESET, content_type="text/html")
            response.set_cookie("ATOP", "session")
            return response

        cookie = self._cookie(request)
        if cookie is None:
            return web.Response(text=FRAMESET, content_type="text/html")

        if self.password and cookie not in self._authed and path != "/login.htm":
            if path == "/tgi/login.tgi":
                return self._login(await request.text(), cookie)
            return web.Response(
                text=LOGIN.format(challenge=self.challenge),
                content_type="text/html",
            )

        if path == "/login.htm":
            return web.Response(
                text=LOGIN.format(challenge=self.challenge),
                content_type="text/html",
            )
        if path == "/home.htm":
            return web.Response(text=self.home, content_type="text/html")
        if path == "/status.htm":
            return web.Response(text=self._status_html(), content_type="text/html")
        if path == "/tgi/status.tgi":
            body = await request.text()
            self.posts.append(body)
            if self.post_reply is not None:
                return web.Response(text=self.post_reply, content_type="text/html")
            self._apply_post(body)
            return web.Response(text=self._status_html(), content_type="text/html")
        return web.Response(text=FRAMESET, content_type="text/html")

    def _login(self, body: str, cookie: str) -> web.Response:
        form = parse_qs(body)
        expected = hashlib.md5(
            f"admin{self.password}{self.challenge}".encode()
        ).hexdigest()
        got = (form.get("Response") or [""])[0]
        if got == expected:
            self._authed.add(cookie)
            return web.Response(text=FRAMESET, content_type="text/html")
        return web.Response(
            text=LOGIN.format(challenge=self.challenge),
            content_type="text/html",
        )

    def _status_html(self) -> str:
        if self.fields is None:
            return self.status
        return render_form(self.fields)

    def _apply_post(self, body: str) -> None:
        if self.fields is None:
            return
        form = parse_qs(body, keep_blank_values=True)
        if "btnVol" in form and "Volume" in form:
            self.fields["Volume"] = form["Volume"][0]
        if "btnBright" in form and "Bright" in form:
            self.fields["Bright"] = form["Bright"][0]
        if "PowerOn" in form:
            self.fields["PJSTATE2"] = "Lamp ON "
            self.fields["PJSTATE"] = "1"
        if "PowerOff" in form:
            self.fields["PJSTATE2"] = "Cooling "
            self.fields["PJSTATE"] = "0"
