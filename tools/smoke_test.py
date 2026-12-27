"""Standalone smoke test for the Dell projector API client.

Runs against a live projector without Home Assistant:

    python tools/smoke_test.py <projector-ip> [--password XXXX] [--command]

By default only reads state. With --command it re-submits the current volume.
--roundtrip changes each SNMP-backed setting and checks the web page.
--cycles turns the lamp off and on. --poll-on and --poll-standby keep polling
for the given number of seconds. Settings changed by those flags are restored
before the script exits.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
import types
from pathlib import Path
from typing import Any

import aiohttp

_PKG = Path(__file__).resolve().parents[1] / "custom_components" / "dell_projector"
_dell = types.ModuleType("dell_projector")
_dell.__path__ = [str(_PKG)]
_dell.__package__ = "dell_projector"
sys.modules.setdefault("dell_projector", _dell)

from dell_projector.api import (  # noqa: E402
    CONTROLS_READY,
    DellProjectorClient,
    DellProjectorError,
    PowerState,
    ProjectorState,
    _settings_from_form,
    state_as_dict,
)
from dell_projector.html_form import HtmlForm  # noqa: E402

ROUNDTRIP_COUNT = 20
COMMAND_MEDIAN_LIMIT = 1.0


def _problem(problems: list[str], message: str) -> None:
    print(f"  FAIL {message}")
    problems.append(message)


async def _web_values(client: DellProjectorClient) -> dict[str, Any]:
    """Read /status.htm on its own, so SNMP values cannot stand in for it."""
    async with client._lock:
        return _settings_from_form(
            HtmlForm(await client._request("GET", "/status.htm"))
        )


def _changes(original: ProjectorState) -> dict[str, tuple[Any, Any]]:
    """Setting name to (test value, original value)."""

    def nearby(value: int | None) -> int:
        return value - 1 if value else 1

    return {
        "brightness": (nearby(original.brightness), original.brightness),
        "contrast": (nearby(original.contrast), original.contrast),
        "volume": (nearby(original.volume), original.volume),
        "blank_screen": (not original.blank_screen, original.blank_screen),
        "aspect": (2 if original.aspect == 1 else 1, original.aspect),
        "eco_mode": (not original.eco_mode, original.eco_mode),
        "source": (118 if original.source_code != 118 else 119, original.source_code),
    }


async def _change(
    client: DellProjectorClient,
    name: str,
    value: Any,
    original: Any,
    problems: list[str],
) -> float | None:
    """Set one value, check it on the web page, and return the command time."""
    key = "source_code" if name == "source" else name
    started = time.perf_counter()
    try:
        await getattr(client, f"async_set_{name}")(value)
        elapsed = time.perf_counter() - started
        shown = (await _web_values(client))[key]
    except DellProjectorError as err:
        _problem(problems, f"{name}={value}: {type(err).__name__} {err}")
        return None
    print(f"  {name:12} {elapsed * 1000:5.0f} ms  set {value}, page shows {shown}")
    # An input with no signal shows no source, so only the original must match.
    no_signal = name == "source" and shown is None and value != original
    if shown != value and not no_signal:
        _problem(problems, f"{name}: set {value}, page shows {shown}")
    return elapsed


async def _roundtrip(client: DellProjectorClient, problems: list[str]) -> None:
    original = await client.async_poll(identity=True)
    changes = _changes(original) if original.controls_ready else {}
    if not changes or None in [value for _test, value in changes.values()]:
        _problem(problems, "a setting could not be read, so none were changed")
        return
    print(f"== Setting round trip, {ROUNDTRIP_COUNT} changes each ==")
    timings: dict[str, list[float]] = {name: [] for name in changes}
    try:
        for index in range(ROUNDTRIP_COUNT):
            for name, values in changes.items():
                elapsed = await _change(
                    client, name, values[index % 2], values[1], problems
                )
                if elapsed is not None:
                    timings[name].append(elapsed)
    finally:
        print("== Restore settings ==")
        for name, (_test, value) in changes.items():
            await _change(client, name, value, value, problems)

    for name, samples in timings.items():
        if not samples:
            continue
        median = statistics.median(samples)
        print(
            f"  {name:12} median {median * 1000:.0f} ms, "
            f"max {max(samples) * 1000:.0f} ms, n={len(samples)}"
        )
        if median > COMMAND_MEDIAN_LIMIT:
            _problem(problems, f"{name}: median {median:.2f}s is over 1s")


async def _wait_for(
    client: DellProjectorClient, wanted: set[PowerState], timeout: float
) -> ProjectorState:
    deadline = time.monotonic() + timeout
    state = await client.async_poll()
    while state.power_state not in wanted and time.monotonic() < deadline:
        await asyncio.sleep(2)
        state = await client.async_poll()
        print(f"  {state.power_status} ({state.power_state.value})")
    return state


async def _cycles(client: DellProjectorClient, count: int, problems: list[str]) -> None:
    print(f"== {count} lamp cycles ==")
    for index in range(count):
        print(f" cycle {index + 1}")
        state = await client.async_poll(identity=True)
        if state.power_state is PowerState.STANDBY:
            await client.async_power(True)
            state = await _wait_for(
                client, {PowerState.ON, PowerState.POWER_SAVING}, 90
            )
        if state.power_state not in {PowerState.ON, PowerState.POWER_SAVING}:
            _problem(problems, f"cycle {index + 1}: lamp did not turn on")
            return
        await client.async_power(False)
        state = await _wait_for(client, {PowerState.COOLING, PowerState.STANDBY}, 30)
        if state.power_state not in {PowerState.COOLING, PowerState.STANDBY}:
            _problem(problems, f"cycle {index + 1}: lamp did not start cooling")
            return
        state = await _wait_for(client, {PowerState.STANDBY}, 240)
        if state.power_state is not PowerState.STANDBY:
            _problem(problems, f"cycle {index + 1}: lamp did not reach standby")
            return
        await client.async_power(True)
        state = await _wait_for(client, {PowerState.ON, PowerState.POWER_SAVING}, 90)
        if state.power_state not in {PowerState.ON, PowerState.POWER_SAVING}:
            _problem(problems, f"cycle {index + 1}: lamp did not turn back on")
            return


async def _poll_for(
    client: DellProjectorClient,
    seconds: float,
    expected: frozenset[PowerState],
    problems: list[str],
) -> None:
    print(f"== Poll for {seconds:.0f}s ==")
    deadline = time.monotonic() + seconds
    next_page = 0.0
    polls: list[float] = []
    pages: list[float] = []
    while time.monotonic() < deadline:
        started = time.perf_counter()
        try:
            state = await client.async_poll()
        except DellProjectorError as err:
            _problem(problems, f"poll: {type(err).__name__} {err}")
        else:
            polls.append(time.perf_counter() - started)
            if state.power_state not in expected:
                _problem(problems, f"poll: unexpected state {state.power_status}")
            if not client.snmp_active:
                _problem(problems, "poll: SNMP stopped answering")
        if time.monotonic() >= next_page:
            next_page = time.monotonic() + 60
            started = time.perf_counter()
            try:
                page = await _web_values(client)
            except DellProjectorError as err:
                _problem(problems, f"web page: {type(err).__name__} {err}")
            else:
                pages.append(time.perf_counter() - started)
                print(f"  {page['power_status']}, page {pages[-1] * 1000:.0f} ms")
        await asyncio.sleep(10)
    for label, samples in (("polls", polls), ("web pages", pages)):
        if samples:
            print(
                f"  {len(samples)} {label}, "
                f"median {statistics.median(samples) * 1000:.0f} ms, "
                f"max {max(samples) * 1000:.0f} ms"
            )


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--password", default=None)
    parser.add_argument(
        "--command",
        action="store_true",
        help="also exercise the command path (re-submits current volume)",
    )
    parser.add_argument(
        "--roundtrip",
        action="store_true",
        help="change each SNMP-backed setting 20 times and restore",
    )
    parser.add_argument(
        "--cycles",
        type=int,
        default=0,
        help="turn the lamp off and on this many times",
    )
    parser.add_argument(
        "--poll-on", type=float, default=0, help="seconds to poll while on"
    )
    parser.add_argument(
        "--poll-standby",
        type=float,
        default=0,
        help="seconds to poll in standby, then turn the lamp back on",
    )
    args = parser.parse_args()

    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        client = DellProjectorClient(args.host, session, password=args.password)
        try:
            print(f"== Validating projector at {args.host} ==")
            state = await client.async_poll(identity=True)
            print(json.dumps(state_as_dict(state), indent=2))
            print(f"SNMP active: {client.snmp_active}")

            problems: list[str] = []
            if not state.mac_address:
                problems.append("MAC address not parsed")
            if state.power_status is None:
                problems.append("power status not parsed")
            if not state.raw_form:
                problems.append("status form state not parsed")

            if args.command:
                volume = state.volume
                if volume is None:
                    problems.append("volume not parsed; skipping command test")
                else:
                    print(f"== Command test: re-submitting volume {volume} ==")
                    state2 = await client.async_set_volume(volume)
                    print(f"Volume after command: {state2.volume}")
                    if state2.volume != volume:
                        problems.append(
                            f"volume changed unexpectedly: {volume} -> {state2.volume}"
                        )

            if args.roundtrip:
                await _roundtrip(client, problems)
            if args.cycles:
                await _cycles(client, args.cycles, problems)
            if args.poll_on:
                await _poll_for(client, args.poll_on, CONTROLS_READY, problems)
            if args.poll_standby:
                await client.async_power(False)
                await _wait_for(client, {PowerState.STANDBY}, 240)
                await _poll_for(
                    client,
                    args.poll_standby,
                    frozenset({PowerState.STANDBY}),
                    problems,
                )
                await client.async_power(True)
                await _wait_for(client, {PowerState.ON, PowerState.POWER_SAVING}, 90)

            if problems:
                print("FAILURES:")
                for problem in problems:
                    print(f"  - {problem}")
                return 1
            print("Smoke test OK")
            return 0
        finally:
            await client.async_close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
