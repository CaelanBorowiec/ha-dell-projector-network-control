"""Capture projector pages and run the one-shot protocol experiments.

Powers the lamp on and off once, changes brightness and volume, then restores
both and returns the projector to standby:

    python tools/probe.py 192.168.1.100 --out tests/fixtures

``--capture-only`` fetches the current pages and prints the serialized power
payload without posting a command. Raw pages are written with the projector's
IP replaced by 192.168.1.100.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import types
from pathlib import Path
from urllib.parse import urlencode

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
_PKG = ROOT / "custom_components" / "dell_projector"
# Load the component as a package without executing __init__.py (that imports
# Home Assistant). api.py uses package-relative imports.
_dell = types.ModuleType("dell_projector")
_dell.__path__ = [str(_PKG)]
_dell.__package__ = "dell_projector"
sys.modules["dell_projector"] = _dell

from dell_projector.api import DellProjectorClient, state_as_dict  # noqa: E402
from dell_projector.html_form import HtmlForm  # noqa: E402

FIXTURE_HOST = "192.168.1.100"
READ_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=10, sock_read=45)
POWER_WAIT_SECONDS = 180
MINIMAL_WAIT_SECONDS = 25

# Image/audio fields a browser can change, and the submit button for each.
SETTING_BUTTONS = {
    "Bright": "btnBright",
    "Contrast": "btnContrast",
    "Volume": "btnVol",
    "PwSave": "btnPwSave",
    "ecoMode": "btnECOMode",
    "PrjMode": "btnPrjMode",
    "PrjSRC": "btnSource",
    "VideoMode": "btnVideo",
    "hide": "btnHide",
    "Aspect": "btnAspect",
}


def _sanitize(text: str, host: str) -> str:
    return text.replace(host, FIXTURE_HOST)


def _power_text(html: str) -> str | None:
    form = HtmlForm(html)
    for name in ("PJSTATE2",):
        value = form.value(name)
        if value is not None:
            return value.strip()
    return None


def _home_status(html: str) -> str | None:
    match = re.search(
        r"Status:</strong></font></td>.*?sans-serif\">\s*(.*?)\s*</font>",
        html,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    return re.sub(r"\s+", " ", match.group(1)).strip()


def _lamp_active(power: str | None, home: str | None = None) -> bool:
    """True when the lamp is on, warming, or in power-saving (still lit)."""
    text = f"{power or ''} {home or ''}".lower()
    return any(token in text for token in ("lamp", "warm", "power saving"))


class Probe:
    """One cookie session against a live projector."""

    def __init__(self, host: str, session: aiohttp.ClientSession) -> None:
        self.host = host
        self._session = session
        self._cookie: str | None = None
        self.log: list[dict[str, object]] = []

    def _url(self, path: str) -> str:
        return f"http://{self.host}{path}"

    def _note(self, event: str, **data: object) -> None:
        row: dict[str, object] = {"t": round(time.time(), 3), "event": event, **data}
        self.log.append(row)
        detail = " ".join(f"{key}={value}" for key, value in data.items())
        print(f"[{event}] {detail}", flush=True)

    async def bootstrap(self) -> str:
        self._cookie = None
        text, _status = await self._raw("GET", "/")
        if self._cookie is None:
            text, _status = await self._raw("GET", "/")
        if "Web Management" not in text:
            raise RuntimeError("host did not return the web management frameset")
        if self._cookie is None:
            raise RuntimeError("no ATOP cookie")
        self._note("bootstrap", cookie=self._cookie)
        return text

    async def _raw(
        self, method: str, path: str, body: str | None = None
    ) -> tuple[str, int]:
        headers = {}
        if self._cookie:
            headers["Cookie"] = self._cookie
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Referer"] = self._url("/status.htm")
        started = time.perf_counter()
        try:
            async with self._session.request(
                method,
                self._url(path),
                data=body,
                headers=headers,
                timeout=READ_TIMEOUT,
            ) as resp:
                text = await resp.text(encoding="iso-8859-1", errors="replace")
                # The cookie is not always visible until the body has been read.
                morsel = resp.cookies.get("ATOP")
                if morsel is not None:
                    self._cookie = f"ATOP={morsel.value}"
                elapsed = time.perf_counter() - started
                self._note(
                    "http",
                    method=method,
                    path=path,
                    status=resp.status,
                    seconds=round(elapsed, 3),
                    bytes=len(text),
                    frameset="<frameset" in text.lower(),
                )
                return text, resp.status
        except TimeoutError:
            elapsed = time.perf_counter() - started
            self._note(
                "timeout",
                method=method,
                path=path,
                seconds=round(elapsed, 3),
            )
            raise
        except aiohttp.ClientError as err:
            elapsed = time.perf_counter() - started
            self._note(
                "error",
                method=method,
                path=path,
                seconds=round(elapsed, 3),
                error=type(err).__name__,
            )
            raise

    async def get(self, path: str) -> str:
        text, _status = await self._raw("GET", path)
        if path != "/" and "<frameset" in text.lower():
            await self.bootstrap()
            text, _status = await self._raw("GET", path)
        return text

    async def post(self, body: str, *, attempts: int = 8) -> str | None:
        """POST /tgi/status.tgi. ``None`` means the write timed out after send.

        ``System busy`` is retried. The firmware returns that page when a
        previous lamp command is still settling, without applying the form.
        """
        text: str | None = None
        for attempt in range(attempts):
            try:
                text, _status = await self._raw("POST", "/tgi/status.tgi", body)
            except TimeoutError:
                return None
            lowered = text.lower()
            if "<frameset" in lowered:
                self._note("post_frameset", bytes=len(text))
                await self.bootstrap()
                continue
            if "system busy" in lowered and attempt + 1 < attempts:
                self._note("post_busy", attempt=attempt, bytes=len(text))
                await asyncio.sleep(20)
                continue
            return text
        return text

    async def snapshot(self, label: str) -> dict[str, str | None]:
        home = await self.get("/home.htm")
        status = await self.get("/status.htm")
        form = HtmlForm(status)
        power = _power_text(status) or _home_status(home)
        fields = {
            "power": power,
            "home_status": _home_status(home),
            "Bright": form.value("Bright"),
            "Contrast": form.value("Contrast"),
            "Volume": form.value("Volume"),
            "PwSave": form.selected("PwSave"),
            "PrjMode": form.selected("PrjMode"),
            "PrjSRC": form.selected("PrjSRC"),
            "VideoMode": form.selected("VideoMode"),
            "ecoMode": form.checked("ecoMode"),
            "hide": form.checked("hide"),
            "Aspect": form.checked("Aspect"),
        }
        self._note("snapshot", label=label, **fields)
        return {"home": home, "status": status, **fields}  # type: ignore[return-value]


def _save(directory: Path, name: str, text: str, host: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(_sanitize(text, host), encoding="utf-8", newline="\n")


async def _watch(probe: Probe, until: set[str], limit: float) -> str | None:
    """Alternate /home.htm and /status.htm until power text is in ``until``."""
    deadline = time.monotonic() + limit
    last = None
    while time.monotonic() < deadline:
        for path, reader in (
            ("/home.htm", _home_status),
            ("/status.htm", _power_text),
        ):
            if time.monotonic() >= deadline:
                break
            try:
                body = await probe.get(path)
            except (TimeoutError, aiohttp.ClientError):
                continue
            text = reader(body)
            last = text
            probe._note("watch", path=path, power=text)
            if text and any(token in text.lower() for token in until):
                return text
    return last


def _encode(pairs: list[tuple[str, str]]) -> str:
    return urlencode(pairs)


def _page_kind(text: str | None) -> str:
    if text is None:
        return "timeout"
    lowered = text.lower()
    if "system busy" in lowered:
        return "busy"
    if "please wait" in lowered:
        return "please_wait"
    if "<frameset" in lowered:
        return "frameset"
    if "pjstate2" in lowered:
        return "status"
    return f"other:{len(text)}"


async def _client_view(host: str) -> dict[str, object]:
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        client = DellProjectorClient(host, session)
        state = await client.async_poll(identity=True)
        return state_as_dict(state)


async def run(host: str, out: Path, *, capture_only: bool) -> int:
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {"host": FIXTURE_HOST, "capture_only": capture_only}
    try:
        report["client_view"] = await _client_view(host)
        print("client view recorded", flush=True)
    except Exception as err:
        report["client_view_error"] = f"{type(err).__name__}: {err}"
        print(f"client view failed: {err}", flush=True)

    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        probe = Probe(host, session)
        await probe.bootstrap()
        standby = await probe.snapshot("standby")
        _save(out, "home_standby.htm", str(standby["home"]), host)
        _save(out, "status_standby.htm", str(standby["status"]), host)
        form = HtmlForm(str(standby["status"]))
        power_on_pairs = form.serialize("PowerOn")
        report["standby_power_on_payload"] = _encode(power_on_pairs)
        print(
            "standby PowerOn payload:", report["standby_power_on_payload"], flush=True
        )

        if capture_only:
            report["log"] = probe.log
            (out / "experiment.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            print("capture only, no commands sent", flush=True)
            return 0

        powered = False
        original: dict[str, str | None] = {}
        try:
            started = (standby.get("power") or "").lower()
            if "standby" not in started:
                probe._note("skip_power_on", power=standby.get("power"))
                report["minimal_power_on"] = "skipped_not_standby"
            else:
                body = _encode([("PowerOn", "Power ON ")])
                probe._note("send_minimal_power_on", body=body)
                response = await probe.post(body)
                report["minimal_power_on"] = (
                    "timeout" if response is None else f"http {len(response)} bytes"
                )
                if response:
                    _save(out, "power_on_minimal_response.htm", response, host)
                seen = _power_text(response) if response else None
                if seen is None or "standby" in seen.lower():
                    seen = await _watch(
                        probe, {"warm", "lamp", "cool"}, MINIMAL_WAIT_SECONDS
                    )
                report["minimal_power_on_result"] = seen
                if seen and "standby" not in seen.lower():
                    powered = True
                    report["power_on_method"] = "minimal"
                    if response:
                        _save(out, "power_on_response.htm", response, host)
                else:
                    probe._note("minimal_power_on_failed")
                    full = _encode(power_on_pairs)
                    probe._note("send_full_power_on", body=full)
                    response = await probe.post(full)
                    report["full_power_on"] = (
                        "timeout" if response is None else f"http {len(response)} bytes"
                    )
                    if response:
                        _save(out, "power_on_response.htm", response, host)
                    seen = await _watch(
                        probe, {"warm", "lamp", "cool"}, MINIMAL_WAIT_SECONDS
                    )
                    report["full_power_on_result"] = seen
                    powered = bool(seen) and "standby" not in seen.lower()
                    report["power_on_method"] = "full_form" if powered else "failed"

            if powered or (
                standby.get("power")
                and "standby" not in str(standby.get("power")).lower()
            ):
                final = await _watch(probe, {"lamp on"}, POWER_WAIT_SECONDS)
                report["reached_lamp_on"] = final
                on = await probe.snapshot("lamp_on")
                _save(out, "home_on.htm", str(on["home"]), host)
                _save(out, "status_on.htm", str(on["status"]), host)
                if _lamp_active(
                    str(on.get("power") or ""), str(on.get("home_status") or "")
                ):
                    original = {key: on.get(key) for key in SETTING_BUTTONS}
                    await _setting_experiments(probe, out, report, on)
            else:
                report["reached_lamp_on"] = None
        finally:
            try:
                await _restore(probe, report, original)
            except Exception as err:
                report["restore_error"] = f"{type(err).__name__}: {err}"
                print(f"restore failed: {err}", flush=True)
            if powered:
                try:
                    await _power_off(probe, out, report)
                except Exception as err:
                    report["power_off_error"] = f"{type(err).__name__}: {err}"
                    print(f"power off failed: {err}", flush=True)
            report["log"] = probe.log
            (out / "experiment.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            print(f"wrote {out / 'experiment.json'}", flush=True)
    return 0


async def _setting_experiments(
    probe: Probe,
    out: Path,
    report: dict[str, object],
    on: dict[str, str | None],
) -> None:
    form = HtmlForm(str(on["status"]))
    bright_raw = form.value("Bright")
    volume_raw = form.value("Volume")
    if bright_raw is None or volume_raw is None:
        report["settings"] = "brightness or volume missing"
        return
    bright = int(bright_raw)
    volume = int(volume_raw)
    bumped = bright + 5 if bright <= 95 else bright - 5
    pairs = form.serialize("btnVol", {"Bright": str(bumped)})
    body = _encode(pairs)
    probe._note("whole_form_test", bright=bright, sent_bright=bumped, volume=volume)
    response = await probe.post(body)
    if response and "system busy" not in response.lower():
        _save(out, "command_response.htm", response, host=probe.host)
    report["whole_form_response"] = _page_kind(response)
    confirmed = await probe.snapshot("after_whole_form")
    report["whole_form"] = {
        "bright_before": bright,
        "bright_sent_in_volume_post": bumped,
        "bright_after": confirmed.get("Bright"),
        "volume_after": confirmed.get("Volume"),
        "other": {
            key: confirmed.get(key)
            for key in (
                "Contrast",
                "PwSave",
                "PrjMode",
                "VideoMode",
                "ecoMode",
                "hide",
                "Aspect",
            )
        },
        "applied_whole_form": str(confirmed.get("Bright")) == str(bumped),
    }

    new_volume = volume + 1 if volume < 20 else volume - 1
    minimal = _encode([("Volume", str(new_volume)), ("btnVol", "Submit")])
    probe._note("minimal_volume_test", body=minimal)
    response = await probe.post(minimal)
    report["minimal_volume_response"] = _page_kind(response)
    if response and "system busy" not in response.lower():
        _save(out, "minimal_volume_response.htm", response, probe.host)
    after_min = await probe.snapshot("after_minimal_volume")
    report["minimal_volume"] = {
        "sent": new_volume,
        "volume_after": after_min.get("Volume"),
        "bright_after": after_min.get("Bright"),
        "volume_changed": str(after_min.get("Volume")) == str(new_volume),
        "bright_unchanged": after_min.get("Bright") == confirmed.get("Bright"),
    }


async def _restore(
    probe: Probe, report: dict[str, object], original: dict[str, str | None]
) -> None:
    if not original:
        report["restore"] = "nothing_to_restore"
        return
    restored: list[str] = []
    try:
        status = await probe.get("/status.htm")
    except (TimeoutError, aiohttp.ClientError) as err:
        report["restore"] = f"could_not_read: {err}"
        return
    form = HtmlForm(status)
    if (_power_text(status) or "").lower().find("lamp") < 0:
        report["restore"] = "skipped_lamp_not_on"
        return
    for field, button in SETTING_BUTTONS.items():
        wanted = original.get(field)
        if wanted is None:
            continue
        current = form.checked(field)
        if current is None:
            current = form.selected(field)
        if current is None:
            current = form.value(field)
        if current == wanted:
            continue
        body = _encode(form.serialize(button, {field: wanted}))
        probe._note("restore", field=field, value=wanted)
        await probe.post(body)
        restored.append(field)
        try:
            status = await probe.get("/status.htm")
        except (TimeoutError, aiohttp.ClientError):
            break
        form = HtmlForm(status)
    report["restore"] = restored or "already_original"


async def _power_off(probe: Probe, out: Path, report: dict[str, object]) -> None:
    """Power off with the full form, retrying when the firmware says it is busy.

    A power command sent while the lamp is still changing gets "System busy"
    and does not change state. Minimal ``PowerOff`` alone was not reliable.
    """
    for attempt in range(6):
        try:
            status = await probe.get("/status.htm")
            home = await probe.get("/home.htm")
        except (TimeoutError, aiohttp.ClientError) as err:
            report["power_off"] = f"could_not_read: {err}"
            await asyncio.sleep(5)
            continue
        status_power = _power_text(status) or ""
        home_power = _home_status(home) or ""
        probe._note(
            "power_off_check",
            status=status_power,
            home=home_power,
            attempt=attempt,
        )
        folded = f"{status_power} {home_power}".lower()
        if "cool" in folded:
            report["power_off_method"] = report.get(
                "power_off_method", "already_cooling"
            )
            report["power_off_result"] = await _watch(
                probe, {"standby"}, POWER_WAIT_SECONDS
            )
            return
        if "standby" in folded and not _lamp_active(status_power, home_power):
            report["power_off_result"] = status_power or home_power
            report.setdefault("power_off_method", "already_standby")
            return
        try:
            body = _encode(HtmlForm(status).serialize("PowerOff"))
        except ValueError:
            body = _encode([("PowerOff", "Power OFF ")])
        probe._note("send_power_off", attempt=attempt)
        response = await probe.post(body)
        if response and "busy" in response.lower():
            _save(out, "power_off_busy.htm", response, probe.host)
            probe._note("power_off_busy", attempt=attempt)
            await asyncio.sleep(20)
            continue
        if response:
            _save(out, "power_off_response.htm", response, probe.host)
            report["power_off_method"] = "full_form"
        seen = await _watch(probe, {"cool", "standby"}, 40)
        if seen and ("cool" in seen.lower() or "standby" in seen.lower()):
            if "standby" not in seen.lower():
                seen = await _watch(probe, {"standby"}, POWER_WAIT_SECONDS)
            report["power_off_result"] = seen
            return
        await asyncio.sleep(10)
    report["power_off_result"] = "still_on"


async def run_settings(host: str, out: Path) -> int:
    """Change brightness and volume on an already-lit lamp, then power off."""
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {"host": FIXTURE_HOST, "mode": "settings-only"}
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        probe = Probe(host, session)
        await probe.bootstrap()
        on = await probe.snapshot("before_settings")
        power = str(on.get("power") or "")
        home = str(on.get("home_status") or "")
        if not _lamp_active(power, home):
            report["error"] = f"lamp not on: status={power!r} home={home!r}"
            report["log"] = probe.log
            (out / "experiment.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            print(report["error"], flush=True)
            return 1
        _save(out, "home_on.htm", str(on["home"]), host)
        _save(out, "status_on.htm", str(on["status"]), host)
        original = {key: on.get(key) for key in SETTING_BUTTONS}
        try:
            await _setting_experiments(probe, out, report, on)
        finally:
            try:
                await _restore(probe, report, original)
            except Exception as err:
                report["restore_error"] = f"{type(err).__name__}: {err}"
                print(f"restore failed: {err}", flush=True)
            try:
                await _power_off(probe, out, report)
            except Exception as err:
                report["power_off_error"] = f"{type(err).__name__}: {err}"
                print(f"power off failed: {err}", flush=True)
            report["log"] = probe.log
            (out / "experiment.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            print(f"wrote {out / 'experiment.json'}", flush=True)
    result = report.get("power_off_result")
    if result == "still_on":
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--out", type=Path, default=Path("tests/fixtures"))
    parser.add_argument(
        "--capture-only",
        action="store_true",
        help="save the current pages and do not send commands",
    )
    parser.add_argument(
        "--settings-only",
        action="store_true",
        help="lamp is already on: run the form experiments, restore, then power off",
    )
    args = parser.parse_args()
    if args.settings_only:
        return asyncio.run(run_settings(args.host, args.out))
    return asyncio.run(run(args.host, args.out, capture_only=args.capture_only))


if __name__ == "__main__":
    raise SystemExit(main())
