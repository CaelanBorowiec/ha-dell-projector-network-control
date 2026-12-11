"""Client behavior against a fake projector and the captured pages."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from urllib.parse import parse_qs

import aiohttp
import pytest

_PKG = Path(__file__).resolve().parents[1] / "custom_components" / "dell_projector"
if "dell_projector" not in sys.modules:
    _dell = types.ModuleType("dell_projector")
    _dell.__path__ = [str(_PKG)]
    _dell.__package__ = "dell_projector"
    sys.modules["dell_projector"] = _dell

from dell_projector.api import (  # noqa: E402
    DellProjectorBusyError,
    DellProjectorClient,
    DellProjectorCommandNotSentError,
    PowerState,
    ProjectorState,
)
from fake_projector import (  # noqa: E402
    BUSY,
    FIXTURES,
    FakeProjector,
)


def _client(
    port: int, session: aiohttp.ClientSession, **kwargs: object
) -> DellProjectorClient:
    return DellProjectorClient(
        "127.0.0.1",
        session,
        port=port,
        read_timeout=0.4,
        **kwargs,  # type: ignore[arg-type]
    )


async def _open(
    fake: FakeProjector, **kwargs: object
) -> tuple[aiohttp.ClientSession, DellProjectorClient, object]:
    runner, port = await fake.start()
    session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
    client = _client(port, session, **kwargs)
    return session, client, runner


async def test_standby_fixture_has_no_picture_settings() -> None:
    async with aiohttp.ClientSession() as session:
        client = DellProjectorClient("127.0.0.1", session)
        state = client._from_pages(
            (FIXTURES / "home_standby.htm").read_text(encoding="utf-8"),
            (FIXTURES / "status_standby.htm").read_text(encoding="utf-8"),
        )
    assert state.projector_name == "D24005"
    assert state.power_state is PowerState.STANDBY
    assert state.eco_mode is None
    assert state.blank_screen is None
    assert state.brightness is None
    assert state.video_mode is None
    assert state.lamp_hours == 1014
    assert "ecoMode" not in state.raw_form


async def test_power_saving_fixture_keeps_picture_settings() -> None:
    async with aiohttp.ClientSession() as session:
        client = DellProjectorClient("127.0.0.1", session)
        state = client._from_pages(
            (FIXTURES / "home_on.htm").read_text(encoding="utf-8"),
            (FIXTURES / "status_on.htm").read_text(encoding="utf-8"),
        )
    assert state.power_state is PowerState.POWER_SAVING
    assert state.controls_ready is True
    assert state.brightness == 67
    assert state.volume == 19
    assert state.eco_mode is True
    assert state.video_mode == 1
    assert 119 in [code for code, _label in state.source_options]


async def test_commands_use_the_updated_form() -> None:
    fake = FakeProjector()
    fake.fields = {
        "PJSTATE": "1",
        "DSP_SOURCE": "121",
        "ERRORSTA": "",
        "PJSTATE2": "Lamp ON ",
        "LAMPHR": "10 hr.",
        "Bright": "50",
        "Contrast": "50",
        "Volume": "10",
        "ecoMode": "27",
    }
    fake.delay = 0.05
    session, client, runner = await _open(fake)
    try:
        await client.async_poll(identity=True)

        async def set_volume() -> None:
            await client.async_set_volume(11)

        async def set_brightness() -> None:
            await client.async_set_brightness(55)

        await asyncio.gather(set_volume(), set_brightness())
        assert len(fake.posts) == 2
        first = parse_qs(fake.posts[0], keep_blank_values=True)
        second = parse_qs(fake.posts[1], keep_blank_values=True)
        if "btnVol" in first:
            assert first["Volume"] == ["11"]
            assert second["Bright"] == ["55"]
            assert second["Volume"] == ["11"]
        else:
            assert first["Bright"] == ["55"]
            assert second["Volume"] == ["11"]
            assert second["Bright"] == ["55"]
        assert client.last_state is not None
        assert {client.last_state.volume, client.last_state.brightness} == {11, 55}
    finally:
        await session.close()
        await runner.cleanup()


async def test_poll_logs_in_again_after_the_session_is_dropped() -> None:
    fake = FakeProjector(password="abcd")
    session, client, runner = await _open(fake, password="abcd")
    try:
        state = await client.async_poll(identity=True)
        assert state.power_state is PowerState.STANDBY
        logins = [item for item in fake.log if item[1] == "/tgi/login.tgi"]
        assert len(logins) == 1
        fake._authed.clear()
        await client.async_poll()
        logins = [item for item in fake.log if item[1] == "/tgi/login.tgi"]
        assert len(logins) == 2
    finally:
        await session.close()
        await runner.cleanup()


async def test_poll_uses_home_until_the_lamp_is_on() -> None:
    fake = FakeProjector()
    session, client, runner = await _open(fake)
    try:
        await client.async_poll(identity=True)
        fake.log.clear()
        await client.async_poll()
        assert ("GET", "/home.htm") in fake.log
        assert ("GET", "/status.htm") not in fake.log
        fake.home = fake.home.replace(">Standby </font>", ">Lamp ON </font>", 1)
        fake.status = (FIXTURES / "status_on.htm").read_text(encoding="utf-8")
        await client.async_poll()
        assert client.last_state is not None
        assert client.last_state.controls_ready
        assert client.last_state.brightness == 67
        fake.log.clear()
        await client.async_poll()
        assert ("GET", "/status.htm") in fake.log
        assert ("GET", "/home.htm") not in fake.log
    finally:
        await session.close()
        await runner.cleanup()


async def test_power_read_timeout_is_unconfirmed_and_connection_failure_is_not() -> (
    None
):
    fake = FakeProjector()
    fake.hang_posts = True
    session, client, runner = await _open(fake)
    try:
        client._state = ProjectorState(
            power_state=PowerState.STANDBY, power_status="Standby"
        )
        state = await client.async_power(True)
        assert state.power_state is PowerState.WARMING_UP
        assert client.transition_pending
    finally:
        await session.close()
        await runner.cleanup()

    async with aiohttp.ClientSession() as closed:
        offline = DellProjectorClient("127.0.0.1", closed, port=1, read_timeout=0.2)
        offline._state = ProjectorState(
            power_state=PowerState.STANDBY, power_status="Standby"
        )
        with pytest.raises(DellProjectorCommandNotSentError):
            await offline.async_power(True)
        assert offline.transition_pending is False


async def test_busy_power_command_does_not_start_a_transition() -> None:
    fake = FakeProjector()
    fake.post_reply = BUSY
    session, client, runner = await _open(fake)
    try:
        client._state = ProjectorState(
            power_state=PowerState.STANDBY, power_status="Standby"
        )
        with pytest.raises(DellProjectorBusyError):
            await client.async_power(True)
        assert client.transition_pending is False
    finally:
        await session.close()
        await runner.cleanup()


def test_transition_clears_when_the_lamp_confirms() -> None:
    client = DellProjectorClient("127.0.0.1", None)  # type: ignore[arg-type]
    client._begin_transition(True)
    overlaid = client._apply_transition(
        ProjectorState(power_state=PowerState.STANDBY, power_status="Standby")
    )
    assert overlaid.power_state is PowerState.WARMING_UP
    confirmed = client._apply_transition(
        ProjectorState(power_state=PowerState.ON, power_status="Lamp ON")
    )
    assert confirmed.power_state is PowerState.ON
    assert client.transition_pending is False
