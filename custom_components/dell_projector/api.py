"""Async client for the Dell projector web management interface.

The projector exposes no JSON API. State is scraped from ``/home.htm`` and
``/status.htm``, and commands are the form posts those pages make. A 7609WU
also answers SNMP, which this client uses for the settings that protocol
covers. See docs/PROTOCOL.md. This module does not import Home Assistant.

On the reference 7609WU only the clicked submit button's field is applied, but
a partial body is harmful: omitted fields get overwritten. Commands therefore
send the whole form, built from the last status page, and may reuse that page
without refetching it first.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any
from urllib.parse import urlencode

import aiohttp

from .html_form import HtmlForm
from .snmp import (
    ASPECT_TO_SNMP,
    ECO_OFF,
    ECO_ON,
    MUTED,
    OBJECT_ID_7609WU,
    OID_ASPECT,
    OID_BRIGHTNESS,
    OID_CONTRAST,
    OID_ECO,
    OID_LAMP_HOURS,
    OID_POWER,
    OID_POWER_REQUEST,
    OID_SOURCE,
    OID_VIDEO_MUTE,
    OID_VOLUME,
    POWER_COOLING,
    POWER_LOW,
    POWER_OFF,
    POWER_ON,
    POWER_WARMING,
    SYS_OBJECT_ID,
    UNMUTED,
    SnmpClient,
    SnmpError,
    SnmpTimeout,
    source_to_http,
    source_to_snmp,
    volume_to_http,
    volume_to_snmp,
)

_LOGGER = logging.getLogger(__name__)

_LOGIN_FORM_MARKER = "/tgi/login.tgi"
_READ_TIMEOUT_SECONDS = 25.0
# The web server sometimes never answers a request, and the next one works.
# Standby /status.htm is the slowest page at about 5.6s.
_GET_TIMEOUT_SECONDS = 10.0
_CONNECT_TIMEOUT_SECONDS = 10.0
# The firmware reports Cooling/Lamp ON within a few seconds. The hold only
# covers that gap; the cool-down itself is a real status and lasts ~130s.
TRANSITION_HOLD_SECONDS = 45.0
# Wait this long before trying SNMP again after it stops answering.
SNMP_RETRY_SECONDS = 15 * 60
# HTTP still refreshes web-only fields this often while SNMP is in use.
HTTP_REFRESH_SECONDS = 60
# Switching back to HDMI-A usually takes about 3.5s to show in SNMP.
_SOURCE_SETTLE_SECONDS = 8.0
# A setting written while the input is switching can be lost, even though SNMP
# reads the new value back.
_SOURCE_HOLD_SECONDS = 5.0

ECO_MODE_ON = 27
ECO_MODE_OFF = 28
HIDE_ON = 85
HIDE_OFF = 170

_SELECT_PLACEHOLDERS: dict[str, frozenset[str]] = {
    "PwSave": frozenset({"99"}),
    "PrjMode": frozenset({"99"}),
    "PrjSRC": frozenset({"0"}),
    "VideoMode": frozenset({"99"}),
}
_SOURCE_CODES = range(113, 121)
# Polled only while the lamp is on. In standby each object takes about 1.3s
# and holds a placeholder, such as 0 lamp hours.
_SNMP_LAMP_ON = {
    "source": OID_SOURCE,
    "mute": OID_VIDEO_MUTE,
    "volume": OID_VOLUME,
    "hours": OID_LAMP_HOURS,
}
_BENIGN_ERRORSTA = frozenset({"", "0", "0x55"})
_REFERERS = {
    "/tgi/status.tgi": "/status.htm",
    "/tgi/password.tgi": "/password.htm",
    "/tgi/login.tgi": "/login.htm",
}


class PowerState(StrEnum):
    """Lamp state derived from the firmware's status text."""

    STANDBY = "standby"
    WARMING_UP = "warming_up"
    ON = "on"
    COOLING = "cooling"
    POWER_SAVING = "power_saving"
    UNKNOWN = "unknown"


# Picture controls answer on these states. Warm-up and cooling do not.
CONTROLS_READY = frozenset({PowerState.ON, PowerState.POWER_SAVING})

_POWER_PHRASES: tuple[tuple[str, PowerState], ...] = (
    ("power saving", PowerState.POWER_SAVING),
    ("warm", PowerState.WARMING_UP),
    ("cool", PowerState.COOLING),
    ("standby", PowerState.STANDBY),
    ("lamp on", PowerState.ON),
)


def _power_from_snmp(
    code: int, previous: ProjectorState | None
) -> tuple[PowerState, str]:
    if code == POWER_ON:
        return PowerState.ON, "Lamp ON"
    if code == POWER_WARMING:
        return PowerState.WARMING_UP, "Warm up"
    if code == POWER_COOLING:
        return PowerState.COOLING, "Cooling"
    if code == POWER_OFF:
        return PowerState.STANDBY, "Standby"
    if code == POWER_LOW:
        # After power-on the agent reports 8 while the page already says
        # Lamp ON. Keep Power Saving only when that was the last page text.
        if previous is not None and previous.power_state is PowerState.POWER_SAVING:
            return PowerState.POWER_SAVING, previous.power_status or "Power Saving"
        return PowerState.ON, "Lamp ON"
    if previous is not None:
        return previous.power_state, previous.power_status or previous.power_state.value
    return PowerState.UNKNOWN, "Unknown"


def power_state_from_text(text: str | None) -> PowerState:
    """Map a firmware status string onto :class:`PowerState`."""
    folded = (text or "").strip().lower()
    for phrase, state in _POWER_PHRASES:
        if phrase in folded:
            return state
    return PowerState.UNKNOWN


class DellProjectorError(Exception):
    """Base error for the Dell projector client."""


class DellProjectorConnectionError(DellProjectorError):
    """Could not reach the projector or got an unusable response."""


class DellProjectorCommandNotSentError(DellProjectorConnectionError):
    """The connection failed before the request was written."""


class DellProjectorNoReplyError(DellProjectorConnectionError):
    """The request was written, but the projector did not answer in time."""


class DellProjectorAuthError(DellProjectorError):
    """Login required or rejected."""


class DellProjectorUnsupportedError(DellProjectorError):
    """The host is reachable but is not a Dell projector web management UI."""


class DellProjectorBusyError(DellProjectorError):
    """The lamp is warming up, cooling down, or the firmware rejected a post."""


@dataclass(frozen=True)
class ProjectorState:
    """Parsed snapshot of one projector."""

    group_name: str | None = None
    projector_name: str | None = None
    location: str | None = None
    contact: str | None = None
    status_text: str | None = None
    power_status: str | None = None
    power_state: PowerState = PowerState.UNKNOWN
    lamp_hours: int | None = None
    firmware_version: str | None = None
    ip_address: str | None = None
    mac_address: str | None = None
    password_enabled: bool | None = None
    source_code: int | None = None
    error_status: str | None = None
    eco_mode: bool | None = None
    blank_screen: bool | None = None
    projection_mode: int | None = None
    video_mode: int | None = None
    power_saving: int | None = None
    aspect: int | None = None
    brightness: int | None = None
    contrast: int | None = None
    volume: int | None = None
    source_options: tuple[tuple[int, str], ...] = ()
    video_mode_options: tuple[tuple[int, str], ...] = ()
    projection_mode_options: tuple[tuple[int, str], ...] = ()
    power_saving_options: tuple[tuple[int, str], ...] = ()
    raw_form: dict[str, str] = field(default_factory=dict)

    @property
    def is_on(self) -> bool:
        """True when the lamp is lit, coming on, or in power saving.

        Cooling and standby are off. Power saving still has a lit lamp and
        answers picture commands on the reference firmware.
        """
        return self.power_state in {
            PowerState.ON,
            PowerState.WARMING_UP,
            PowerState.POWER_SAVING,
        }

    @property
    def controls_ready(self) -> bool:
        """True when picture and audio commands are meaningful."""
        return self.power_state in CONTROLS_READY


def _home_value(html: str, label: str) -> str | None:
    match = re.search(
        rf"{re.escape(label)}:</strong></font></td>"
        rf".*?sans-serif\">\s*(.*?)\s*</font>",
        html,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    return re.sub(r"\s+", " ", match.group(1)).strip()


def _lamp_hours(text: str | None) -> int | None:
    if not text:
        return None
    digits = re.search(r"\d+", text)
    return int(digits.group(0)) if digits else None


def _optional_int(raw: str | None, *, allowed: set[int] | None = None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw.strip())
    except ValueError:
        return None
    if allowed is not None and value not in allowed:
        return None
    return value


def _select_options(
    form: HtmlForm, name: str, skip: frozenset[str]
) -> tuple[tuple[int, str], ...]:
    parsed: list[tuple[int, str]] = []
    for value, label in form.options(name):
        if value in skip:
            continue
        try:
            parsed.append((int(value), label))
        except ValueError:
            continue
    return tuple(parsed)


def _error_status(form: HtmlForm) -> str | None:
    visible = (form.value("ERRORSTA2") or "").strip()
    if visible:
        return visible
    hidden = (form.value("ERRORSTA") or "").strip()
    if hidden.lower() in _BENIGN_ERRORSTA:
        return None
    if power_state_from_text(hidden) is not PowerState.UNKNOWN:
        return None
    return hidden or None


def _raw_form(form: HtmlForm) -> dict[str, str]:
    """Controls a browser would consider successful, excluding submit buttons."""
    raw: dict[str, str] = {}
    for name in (
        "PJSTATE",
        "DSP_SOURCE",
        "ERRORSTA",
        "FREEZE0",
        "HIDE0",
        "PJSTATE2",
        "LAMPHR",
        "ERRORSTA2",
        "Bright",
        "Contrast",
        "Volume",
    ):
        value = form.value(name)
        if value is not None:
            raw[name] = value
    for name in ("ecoMode", "hide", "Aspect"):
        value = form.checked(name)
        if value is not None:
            raw[name] = value
    for name in ("PwSave", "PrjMode", "PrjSRC", "VideoMode"):
        value = form.selected(name)
        if value is not None:
            raw[name] = value
    return raw


def _settings_from_form(form: HtmlForm) -> dict[str, Any]:
    power_state = power_state_from_text(form.value("PJSTATE2"))
    live = power_state in CONTROLS_READY

    def code(name: str) -> int | None:
        if not live:
            return None
        raw = form.selected(name)
        if raw is None or raw in _SELECT_PLACEHOLDERS.get(name, frozenset()):
            return None
        return _optional_int(raw)

    eco = _optional_int(form.checked("ecoMode")) if live else None
    hide = _optional_int(form.checked("hide")) if live else None
    aspect = _optional_int(form.checked("Aspect"), allowed={1, 2, 3}) if live else None
    source = _optional_int(form.value("DSP_SOURCE"), allowed=set(_SOURCE_CODES))
    if not live:
        source = None
    return {
        "power_status": (form.value("PJSTATE2") or "").strip() or None,
        "power_state": power_state,
        "lamp_hours": _lamp_hours(form.value("LAMPHR")),
        "source_code": source,
        "error_status": _error_status(form),
        "eco_mode": True
        if eco == ECO_MODE_ON
        else False
        if eco == ECO_MODE_OFF
        else None,
        "blank_screen": True
        if hide == HIDE_ON
        else False
        if hide == HIDE_OFF
        else None,
        "projection_mode": code("PrjMode"),
        "video_mode": code("VideoMode"),
        "power_saving": code("PwSave"),
        "aspect": aspect,
        "brightness": _optional_int(form.value("Bright")) if live else None,
        "contrast": _optional_int(form.value("Contrast")) if live else None,
        "volume": _optional_int(form.value("Volume")) if live else None,
        "source_options": _select_options(form, "PrjSRC", frozenset({"0"})),
        "video_mode_options": _select_options(form, "VideoMode", frozenset({"99"})),
        "projection_mode_options": _select_options(form, "PrjMode", frozenset({"99"})),
        "power_saving_options": _select_options(form, "PwSave", frozenset({"99"})),
        "raw_form": _raw_form(form),
    }


class DellProjectorClient:
    """Client for one projector, identified by host and optional password."""

    def __init__(
        self,
        host: str,
        session: aiohttp.ClientSession,
        password: str | None = None,
        *,
        port: int = 80,
        read_timeout: float = _READ_TIMEOUT_SECONDS,
        snmp_port: int = 161,
        snmp_timeout: float = 3.0,
    ) -> None:
        self._host = host
        self._port = port
        self._session = session
        self._password = password or None
        self._read_timeout = read_timeout
        self._cookie: str | None = None
        self._lock = asyncio.Lock()
        self._state: ProjectorState | None = None
        self._form: HtmlForm | None = None
        # (want_on, deadline monotonic). Set only after a power command is sent.
        self._transition: tuple[bool, float] | None = None
        self._snmp = SnmpClient(host, port=snmp_port, timeout=snmp_timeout)
        self._snmp_supported = False
        self._snmp_retry_at = 0.0
        # Set once the agent has answered a write.
        self._snmp_write_confirmed = False
        self._snmp_write_retry_at = 0.0
        self._source_settled_at = 0.0
        self._last_http = 0.0

    @property
    def host(self) -> str:
        return self._host

    @property
    def last_state(self) -> ProjectorState | None:
        return self._state

    @property
    def snmp_active(self) -> bool:
        """True when this 7609WU is answering SNMP reads."""
        return self._snmp_supported

    @property
    def transition_pending(self) -> bool:
        if self._transition is None:
            return False
        return time.monotonic() < self._transition[1]

    def _url(self, path: str) -> str:
        if self._port == 80:
            return f"http://{self._host}{path}"
        return f"http://{self._host}:{self._port}{path}"

    def _timeout(self, method: str) -> aiohttp.ClientTimeout:
        read = self._read_timeout
        if method == "GET":
            read = min(read, _GET_TIMEOUT_SECONDS)
        return aiohttp.ClientTimeout(
            total=None, connect=_CONNECT_TIMEOUT_SECONDS, sock_read=read
        )

    def _begin_transition(self, want_on: bool) -> None:
        self._transition = (want_on, time.monotonic() + TRANSITION_HOLD_SECONDS)

    def _apply_transition(self, state: ProjectorState) -> ProjectorState:
        """Hide a stale status reading for a few seconds after power on or off."""
        pending = self._transition
        if pending is None:
            return state
        want_on, deadline = pending
        if time.monotonic() >= deadline:
            self._transition = None
            return state
        if want_on and state.power_state in {PowerState.ON, PowerState.POWER_SAVING}:
            self._transition = None
            return state
        if not want_on and state.power_state == PowerState.STANDBY:
            self._transition = None
            return state
        if want_on and state.power_state == PowerState.WARMING_UP:
            return state
        if not want_on and state.power_state == PowerState.COOLING:
            return state
        # The page still shows the pre-command state.
        if want_on and state.power_state == PowerState.STANDBY:
            return replace(
                state, power_state=PowerState.WARMING_UP, power_status="Warm up"
            )
        if not want_on and state.power_state in CONTROLS_READY:
            return replace(
                state, power_state=PowerState.COOLING, power_status="Cooling"
            )
        return state

    async def _raw(self, method: str, path: str, body: str | None = None) -> str:
        try:
            return await self._send(method, path, body)
        except DellProjectorNoReplyError:
            # A post may have been applied, so only reads are repeated.
            if method != "GET":
                raise
        return await self._send(method, path, body)

    async def _send(self, method: str, path: str, body: str | None) -> str:
        headers: dict[str, str] = {}
        if self._cookie:
            headers["Cookie"] = self._cookie
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        referer = _REFERERS.get(path)
        if referer:
            headers["Referer"] = self._url(referer)
        try:
            async with self._session.request(
                method,
                self._url(path),
                data=body,
                headers=headers,
                timeout=self._timeout(method),
            ) as resp:
                # Read the body before the cookie. On this HTTP/1.0 server the
                # Set-Cookie header is sometimes absent until the body arrives.
                text = await resp.text(encoding="iso-8859-1", errors="replace")
                self._take_cookie(resp)
                return text
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as err:
            raise DellProjectorCommandNotSentError(
                f"Could not connect to projector at {self._host}: {err}"
            ) from err
        except (aiohttp.SocketTimeoutError, TimeoutError) as err:
            raise DellProjectorNoReplyError(
                f"Projector at {self._host} did not answer {path}"
            ) from err
        except aiohttp.ClientError as err:
            raise DellProjectorConnectionError(
                f"Error talking to projector at {self._host}: {err}"
            ) from err

    def _take_cookie(self, resp: aiohttp.ClientResponse) -> None:
        morsel = resp.cookies.get("ATOP")
        if morsel is not None and morsel.value:
            self._cookie = f"ATOP={morsel.value}"
            return
        for key, value in resp.raw_headers:
            if key.lower() == b"set-cookie" and b"ATOP=" in value:
                self._cookie = value.decode("latin1").split(";", 1)[0]
                return

    async def _bootstrap(self) -> str:
        self._cookie = None
        text = await self._raw("GET", "/")
        if self._cookie is None:
            text = await self._raw("GET", "/")
        if "Web Management" not in text:
            raise DellProjectorUnsupportedError(
                f"Host {self._host} does not look like a supported Dell "
                "web management interface"
            )
        if self._cookie is None:
            raise DellProjectorConnectionError(
                f"Projector at {self._host} did not provide a session cookie"
            )
        return text

    @staticmethod
    def _is_login_page(text: str) -> bool:
        return _LOGIN_FORM_MARKER in text

    @staticmethod
    def _is_frameset(text: str) -> bool:
        return "<frameset" in text.lower()

    @staticmethod
    def _is_status_page(text: str) -> bool:
        return "PJSTATE2" in text or 'NAME="PJSTATE"' in text

    async def _login(self) -> None:
        if not self._password:
            raise DellProjectorAuthError(
                f"Projector at {self._host} requires an admin password"
            )
        text = await self._raw("GET", "/login.htm")
        match = re.search(
            r'NAME\s*=\s*"Challenge"\s+VALUE\s*=\s*"([^"]*)"', text, re.DOTALL
        )
        if not match:
            match = re.search(
                r'"Challenge"[^>]*VALUE\s*=\s*\n?"([^"]*)"', text, re.DOTALL
            )
        if not match:
            raise DellProjectorConnectionError(
                f"Could not find login challenge on projector at {self._host}"
            )
        digest = hashlib.md5(
            f"admin{self._password}{match.group(1)}".encode()
        ).hexdigest()
        text = await self._raw(
            "POST",
            "/tgi/login.tgi",
            urlencode(
                [
                    ("user", "0"),
                    ("Username", "1"),
                    ("Password", ""),
                    ("Challenge", ""),
                    ("Response", digest),
                    ("Submitbtn", "Login"),
                ]
            ),
        )
        if self._is_login_page(text):
            raise DellProjectorAuthError(
                f"Projector at {self._host} rejected the admin password"
            )

    async def _request(
        self,
        method: str,
        path: str,
        body: str | None = None,
        *,
        retry: bool = True,
    ) -> str:
        """One request, establishing the session and logging in when required."""
        if self._cookie is None:
            await self._bootstrap()
        text = await self._raw(method, path, body)
        saw_login = self._is_login_page(text)
        needs_session = saw_login or (path != "/" and self._is_frameset(text))
        if not needs_session or not retry:
            return text
        # Content pages come back as the login form when a password is set,
        # even though GET / itself is still the frameset.
        landing = await self._bootstrap()
        if saw_login or self._is_login_page(landing):
            await self._login()
        text = await self._raw(method, path, body)
        if self._is_login_page(text):
            raise DellProjectorAuthError(
                f"Projector at {self._host} requires a valid admin password"
            )
        if path != "/" and self._is_frameset(text):
            raise DellProjectorConnectionError(
                f"Projector at {self._host} keeps returning the frameset; "
                "session could not be established"
            )
        return text

    def _remember(self, state: ProjectorState) -> ProjectorState:
        state = self._apply_transition(state)
        self._state = state
        return state

    async def _detect_snmp(self) -> None:
        if time.monotonic() < self._snmp_retry_at:
            return
        try:
            object_id = (await self._snmp.get([SYS_OBJECT_ID]))[0]
        except SnmpError:
            object_id = None
        self._snmp_supported = object_id == OBJECT_ID_7609WU
        if not self._snmp_supported:
            self._snmp_lost()

    def _snmp_lost(self) -> None:
        self._snmp_supported = False
        self._snmp_retry_at = time.monotonic() + SNMP_RETRY_SECONDS
        self._snmp.close()

    async def _read_snmp_live(self) -> dict[str, int] | None:
        """Read the values that are polled over SNMP, or None if it is silent."""
        live = await self._snmp_integers({"power": OID_POWER})
        if live is not None and live["power"] in {POWER_ON, POWER_LOW}:
            lamp_on = await self._snmp_integers(_SNMP_LAMP_ON)
            live = None if lamp_on is None else live | lamp_on
        if live is None:
            self._snmp_lost()
        return live

    async def _snmp_integers(self, objects: dict[str, str]) -> dict[str, int] | None:
        for _attempt in range(2):
            try:
                values = await self._snmp.get(list(objects.values()))
            except SnmpTimeout:
                continue
            except SnmpError:
                return None
            integers = [value for value in values if isinstance(value, int)]
            if len(integers) != len(objects):
                return None
            return dict(zip(objects, integers, strict=True))
        return None

    def _apply_snmp(
        self, state: ProjectorState, live: dict[str, int]
    ) -> ProjectorState:
        power_state, power_status = _power_from_snmp(live["power"], state)
        state = replace(state, power_state=power_state, power_status=power_status)
        if "source" not in live:
            return replace(state, source_code=None, blank_screen=None, volume=None)
        return replace(
            state,
            lamp_hours=live["hours"],
            source_code=source_to_http(live["source"]),
            blank_screen=live["mute"] == MUTED,
            volume=volume_to_http(live["volume"]),
        )

    @property
    def _snmp_writable(self) -> bool:
        return self._snmp_supported and time.monotonic() >= self._snmp_write_retry_at

    def _pause_snmp_writes(self) -> None:
        self._snmp_write_confirmed = False
        self._snmp_write_retry_at = time.monotonic() + SNMP_RETRY_SECONDS

    async def _snmp_write(self, oid: str, value: int) -> bool:
        """Write a setting. False means the caller should use the web form."""
        if not self._snmp_writable:
            return False
        try:
            await self._snmp.set_int(oid, value)
        except SnmpTimeout:
            # The agent ignores a wrong write community instead of refusing it.
            self._pause_snmp_writes()
            return False
        except SnmpError:
            return False
        self._snmp_write_confirmed = True
        return True

    async def _snmp_set(self, oid: str, value: int) -> bool:
        await asyncio.sleep(max(0.0, self._source_settled_at - time.monotonic()))
        if not await self._snmp_write(oid, value):
            return False
        try:
            return (await self._snmp.get([oid]))[0] == value
        except SnmpError:
            return False

    async def _snmp_set_source(self, code: int) -> bool:
        wanted = source_to_snmp(code)
        accepted = {wanted}
        if self._state is not None and self._state.source_code in _SOURCE_CODES:
            # Leaving a live input reads 0 until the new one has a signal.
            accepted.add(0)
        if code not in _SOURCE_CODES or not await self._snmp_write(OID_SOURCE, wanted):
            return False
        self._source_settled_at = time.monotonic() + _SOURCE_HOLD_SECONDS
        deadline = time.monotonic() + _SOURCE_SETTLE_SECONDS
        while time.monotonic() < deadline:
            try:
                if (await self._snmp.get([OID_SOURCE]))[0] in accepted:
                    return True
            except SnmpError:
                return False
            await asyncio.sleep(0.4)
        return False

    async def _set_value(
        self,
        oid: str,
        snmp_value: int | None,
        button: str,
        field: str,
        web_value: int,
        **changes: Any,
    ) -> ProjectorState:
        """Change one setting over SNMP, or through the web form if that fails."""
        async with self._lock:
            if snmp_value is not None and await self._snmp_set(oid, snmp_value):
                return self._after_snmp(**changes)
            return await self._command_locked(button, field, str(web_value))

    def _after_snmp(self, **changes: Any) -> ProjectorState:
        # The saved form still has the old value. Fetch it again before a post.
        self._form = None
        return self._remember(replace(self._state or ProjectorState(), **changes))

    def _from_pages(self, home: str | None, status: str | None) -> ProjectorState:
        base = self._state
        identity: dict[str, Any] = {}
        home_power: str | None = None
        if home is not None:
            identity = {
                "group_name": _home_value(home, "Group Name"),
                "projector_name": _home_value(home, "Projector Name"),
                "location": _home_value(home, "Location"),
                "contact": _home_value(home, "Contact"),
                "firmware_version": _home_value(home, "Firmware Version"),
                "ip_address": _home_value(home, "IP Address"),
                "mac_address": _home_value(home, "MAC Address"),
            }
            home_power = _home_value(home, "Status")
            admin = _home_value(home, "Admin Password")
            if admin is not None:
                identity["password_enabled"] = not admin.lower().startswith("not")
            hours = _lamp_hours(_home_value(home, "Lamp Hours"))
            if hours is not None:
                identity["lamp_hours"] = hours

        settings: dict[str, Any] | None = None
        if status is not None and self._is_status_page(status):
            form = HtmlForm(status)
            self._form = form
            settings = _settings_from_form(form)

        power_text = None
        if settings and settings.get("power_status"):
            power_text = settings["power_status"]
        elif home_power:
            power_text = home_power
        elif base is not None:
            power_text = base.power_status
        power_state = power_state_from_text(power_text)
        if settings and settings["power_state"] is not PowerState.UNKNOWN:
            power_state = settings["power_state"]

        keep = (
            settings is None
            and base is not None
            and base.power_state in CONTROLS_READY
            and power_state in CONTROLS_READY
        )

        def carried(name: str) -> Any:
            if settings is not None and name in settings:
                return settings[name]
            if keep and base is not None:
                return getattr(base, name)
            if base is not None and name.endswith("_options"):
                return getattr(base, name)
            return None

        lamp_hours = identity.get("lamp_hours")
        if lamp_hours is None and settings is not None:
            lamp_hours = settings.get("lamp_hours")
        if lamp_hours is None and base is not None:
            lamp_hours = base.lamp_hours

        def ident(name: str) -> Any:
            if name in identity and identity[name] is not None:
                return identity[name]
            if base is not None:
                return getattr(base, name)
            return None

        return ProjectorState(
            group_name=ident("group_name"),
            projector_name=ident("projector_name"),
            location=ident("location"),
            contact=ident("contact"),
            status_text=home_power
            if home is not None
            else (base.status_text if base else None),
            power_status=power_text,
            power_state=power_state,
            lamp_hours=lamp_hours,
            firmware_version=ident("firmware_version"),
            ip_address=ident("ip_address"),
            mac_address=ident("mac_address"),
            password_enabled=ident("password_enabled"),
            source_code=carried("source_code"),
            error_status=carried("error_status"),
            eco_mode=carried("eco_mode"),
            blank_screen=carried("blank_screen"),
            projection_mode=carried("projection_mode"),
            video_mode=carried("video_mode"),
            power_saving=carried("power_saving"),
            aspect=carried("aspect"),
            brightness=carried("brightness"),
            contrast=carried("contrast"),
            volume=carried("volume"),
            source_options=carried("source_options") or (),
            video_mode_options=carried("video_mode_options") or (),
            projection_mode_options=carried("projection_mode_options") or (),
            power_saving_options=carried("power_saving_options") or (),
            raw_form=settings["raw_form"]
            if settings is not None
            else (dict(base.raw_form) if keep and base is not None else {}),
        )

    async def _ensure_form(self) -> HtmlForm:
        if self._form is not None and self._state is not None:
            form_power = power_state_from_text(self._form.value("PJSTATE2"))
            same = form_power == self._state.power_state
            both_ready = (
                form_power in CONTROLS_READY
                and self._state.power_state in CONTROLS_READY
            )
            if same or both_ready:
                return self._form
        status = await self._request("GET", "/status.htm")
        self._state = self._from_pages(None, status)
        if self._form is None:
            raise DellProjectorConnectionError(
                f"Projector at {self._host} did not return a status form"
            )
        return self._form

    async def async_poll(self, *, identity: bool = False) -> ProjectorState:
        """Read the projector.

        The first call, and any call with ``identity=True``, fetches both
        pages. Later calls fetch the cheaper ``/home.htm`` while the lamp is
        off, and ``/status.htm`` while it is on or cooling. While SNMP
        is in use the pages are read once a minute and when the lamp changes
        state. A page that was just read wins, because SNMP can be seconds
        behind it after a power command.
        """
        async with self._lock:
            live = await self._read_snmp_live() if self._snmp_supported else None
            changed = False
            if live is not None and self._state is not None and not identity:
                state = self._apply_transition(self._apply_snmp(self._state, live))
                changed = state.power_state != self._state.power_state
                page_due = time.monotonic() - self._last_http >= HTTP_REFRESH_SECONDS
                if not page_due and not changed:
                    return self._remember(state)
            try:
                state = await self._read_pages(identity=identity, changed=changed)
            except DellProjectorConnectionError as err:
                if live is None or self._state is None:
                    raise
                _LOGGER.debug("Using SNMP only for %s: %s", self._host, err)
                state = self._apply_snmp(self._state, live)
            self._last_http = time.monotonic()
            if not self._snmp_supported:
                await self._detect_snmp()
            return self._remember(state)

    async def _read_pages(
        self, *, identity: bool = False, changed: bool = False
    ) -> ProjectorState:
        if self._state is None or identity:
            home = await self._request("GET", "/home.htm")
            status = await self._request("GET", "/status.htm")
            return self._from_pages(home, status)
        # /home.htm goes on saying Cooling until /status.htm is read.
        lit_or_cooling = CONTROLS_READY | {PowerState.COOLING}
        if changed or self._state.power_state in lit_or_cooling:
            status = await self._request("GET", "/status.htm")
            return self._from_pages(None, status)
        home = await self._request("GET", "/home.htm")
        state = self._from_pages(home, None)
        # Home is the cheap poll while the lamp is off. When it reports
        # the lamp is up, the picture values live on /status.htm.
        if state.power_state in CONTROLS_READY:
            status = await self._request("GET", "/status.htm")
            state = self._from_pages(home, status)
        return state

    async def _post_status(self, pairs: list[tuple[str, str]]) -> str:
        body = urlencode(pairs)
        _LOGGER.debug("POST /tgi/status.tgi to %s: %s", self._host, body)
        return await self._request("POST", "/tgi/status.tgi", body)

    def _adopt_response(self, text: str) -> ProjectorState:
        if self._is_status_page(text):
            return self._remember(self._from_pages(None, text))
        if self._state is None:
            return self._remember(ProjectorState())
        return self._remember(self._state)

    async def async_command(
        self,
        button: str,
        field: str | None = None,
        value: str | None = None,
    ) -> ProjectorState:
        """Submit one status-page button. ``field``/``value`` override that control."""
        async with self._lock:
            return await self._command_locked(button, field, value)

    async def _command_locked(
        self,
        button: str,
        field: str | None = None,
        value: str | None = None,
    ) -> ProjectorState:
        form = await self._ensure_form()
        overrides: dict[str, str] | None = (
            {field: value} if field is not None and value is not None else None
        )
        text = await self._post_status(form.serialize(button, overrides))
        if "system busy" in text.lower():
            raise DellProjectorBusyError(
                f"Projector at {self._host} is busy and did not apply the command"
            )
        self._last_http = time.monotonic()
        return self._adopt_response(text)

    async def async_power(self, on: bool) -> ProjectorState:
        """Turn the lamp on or off.

        A read timeout after the command counts as sent but unconfirmed. A
        connection failure does not start the transition. Neither is sent
        again, over SNMP or the web.
        """
        async with self._lock:
            if self._state is None:
                home = await self._request("GET", "/home.htm")
                self._state = self._from_pages(home, None)
            state = self._apply_transition(self._state)
            self._state = state

            if self._transition is not None and self._transition[0] is on:
                return state
            if on and state.power_state in CONTROLS_READY:
                return state
            if not on and state.power_state == PowerState.STANDBY:
                return state
            if state.power_state in {PowerState.WARMING_UP, PowerState.COOLING}:
                state = self._remember(await self._read_pages())
                if state.power_state in {PowerState.WARMING_UP, PowerState.COOLING}:
                    raise DellProjectorBusyError(
                        f"Projector at {self._host} is "
                        f"{state.power_status or state.power_state.value}"
                    )
                if on and state.power_state in CONTROLS_READY:
                    return state
                if not on and state.power_state == PowerState.STANDBY:
                    return state

            if await self._snmp_power_ready(state):
                sent = await self._snmp_power(on, state)
                if sent is not None:
                    return sent
            return await self._web_power(on, state)

    async def _snmp_power_ready(self, state: ProjectorState) -> bool:
        """True once the agent is known to accept writes.

        A wrong write community looks the same as a lost reply, and a power
        command with a lost reply is not repeated. Writing the current volume
        back settles that first. In standby the web form is used instead.
        """
        if not self._snmp_writable or self._snmp_write_confirmed:
            return self._snmp_writable
        if state.power_state not in CONTROLS_READY:
            return False
        try:
            volume = (await self._snmp.get([OID_VOLUME]))[0]
        except SnmpError:
            return False
        return isinstance(volume, int) and await self._snmp_write(OID_VOLUME, volume)

    async def _snmp_power(
        self, on: bool, state: ProjectorState
    ) -> ProjectorState | None:
        """Send a power command. None means the agent refused it."""
        try:
            await self._snmp.set_int(OID_POWER_REQUEST, POWER_ON if on else POWER_OFF)
        except SnmpTimeout:
            _LOGGER.debug("SNMP power command to %s got no reply", self._host)
            self._pause_snmp_writes()
        except SnmpError:
            return None
        self._form = None
        self._begin_transition(on)
        # The transition covers the seconds before the agent's own reading moves.
        return self._remember(state)

    async def _web_power(self, on: bool, state: ProjectorState) -> ProjectorState:
        if on and state.power_state == PowerState.STANDBY:
            pairs = [("PowerOn", "Power ON ")]
        else:
            form = await self._ensure_form()
            pairs = form.serialize("PowerOn" if on else "PowerOff")

        try:
            text = await self._post_status(pairs)
        except DellProjectorNoReplyError:
            _LOGGER.debug(
                "Power %s to %s got no reply; treating it as sent",
                "on" if on else "off",
                self._host,
            )
            self._begin_transition(on)
            return self._remember(state)
        except DellProjectorCommandNotSentError:
            raise

        if self._is_frameset(text):
            await self._bootstrap()
            home = await self._request("GET", "/home.htm")
            checked = self._from_pages(home, None)
            moved = (on and checked.power_state != PowerState.STANDBY) or (
                not on and checked.power_state not in CONTROLS_READY
            )
            if not moved:
                text = await self._post_status(pairs)
            else:
                self._begin_transition(on)
                return self._remember(checked)

        if "system busy" in text.lower():
            raise DellProjectorBusyError(
                f"Projector at {self._host} is busy and did not change power"
            )
        self._begin_transition(on)
        if self._is_status_page(text):
            return self._remember(self._from_pages(None, text))
        return self._remember(state)

    async def async_set_power_saving(self, minutes: int) -> ProjectorState:
        return await self.async_command("btnPwSave", "PwSave", str(minutes))

    async def async_set_eco_mode(self, enabled: bool) -> ProjectorState:
        return await self._set_value(
            OID_ECO,
            ECO_ON if enabled else ECO_OFF,
            "btnECOMode",
            "ecoMode",
            ECO_MODE_ON if enabled else ECO_MODE_OFF,
            eco_mode=enabled,
        )

    async def async_set_projection_mode(self, code: int) -> ProjectorState:
        return await self.async_command("btnPrjMode", "PrjMode", str(code))

    async def async_set_source(self, code: int) -> ProjectorState:
        async with self._lock:
            if await self._snmp_set_source(code):
                return self._after_snmp(source_code=code)
            return await self._command_locked("btnSource", "PrjSRC", str(code))

    async def async_set_video_mode(self, code: int) -> ProjectorState:
        return await self.async_command("btnVideo", "VideoMode", str(code))

    async def async_set_blank_screen(self, enabled: bool) -> ProjectorState:
        return await self._set_value(
            OID_VIDEO_MUTE,
            MUTED if enabled else UNMUTED,
            "btnHide",
            "hide",
            HIDE_ON if enabled else HIDE_OFF,
            blank_screen=enabled,
        )

    async def async_set_aspect(self, code: int) -> ProjectorState:
        return await self._set_value(
            OID_ASPECT,
            ASPECT_TO_SNMP.get(code),
            "btnAspect",
            "Aspect",
            code,
            aspect=code,
        )

    async def async_set_brightness(self, value: int) -> ProjectorState:
        return await self._set_value(
            OID_BRIGHTNESS, value, "btnBright", "Bright", value, brightness=value
        )

    async def async_set_contrast(self, value: int) -> ProjectorState:
        return await self._set_value(
            OID_CONTRAST, value, "btnContrast", "Contrast", value, contrast=value
        )

    async def async_set_volume(self, value: int) -> ProjectorState:
        return await self._set_value(
            OID_VOLUME, volume_to_snmp(value), "btnVol", "Volume", value, volume=value
        )

    async def async_auto_adjust(self) -> ProjectorState:
        return await self.async_command("btnAutoAdj")

    async def async_close(self) -> None:
        """Close the HTTP session and SNMP socket owned by this client."""
        self._snmp.close()
        await self._session.close()

    async def async_set_admin_password(
        self, password: str, *, snmp_write_community: str = "private"
    ) -> None:
        """Enable the web admin password. Not exposed as an entity."""
        payload = urlencode(
            [
                ("stateadm", "1"),
                ("new_admin", password),
                ("verify_admin", password),
                ("Submit_admin", "Submit"),
                ("snmp_pwdtable", snmp_write_community),
            ]
        )
        async with self._lock:
            await self._request("POST", "/tgi/password.tgi", payload)
            self._password = password or None

    async def async_disable_admin_password(self) -> None:
        """Turn off the web admin password requirement."""
        async with self._lock:
            await self._request(
                "POST",
                "/tgi/password.tgi",
                urlencode([("stateadm", "0"), ("btn_secuadm", "Submit")]),
            )
            self._password = None


def state_as_dict(state: ProjectorState) -> dict[str, Any]:
    """Serializable snapshot used by diagnostics and the smoke test."""
    return {
        "group_name": state.group_name,
        "projector_name": state.projector_name,
        "location": state.location,
        "contact": state.contact,
        "status_text": state.status_text,
        "power_status": state.power_status,
        "power_state": state.power_state.value,
        "is_on": state.is_on,
        "controls_ready": state.controls_ready,
        "lamp_hours": state.lamp_hours,
        "firmware_version": state.firmware_version,
        "ip_address": state.ip_address,
        "mac_address": state.mac_address,
        "password_enabled": state.password_enabled,
        "source_code": state.source_code,
        "error_status": state.error_status,
        "eco_mode": state.eco_mode,
        "blank_screen": state.blank_screen,
        "projection_mode": state.projection_mode,
        "video_mode": state.video_mode,
        "power_saving": state.power_saving,
        "aspect": state.aspect,
        "brightness": state.brightness,
        "contrast": state.contrast,
        "volume": state.volume,
        "source_options": [code for code, _label in state.source_options],
        "video_mode_options": [code for code, _label in state.video_mode_options],
        "projection_mode_options": [
            code for code, _label in state.projection_mode_options
        ],
        "power_saving_options": [code for code, _label in state.power_saving_options],
        "raw_form": dict(state.raw_form),
    }
