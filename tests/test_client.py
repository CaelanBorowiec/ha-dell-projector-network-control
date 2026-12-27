"""Client behavior against a fake projector and the captured pages."""

from __future__ import annotations

import asyncio
import time
from urllib.parse import parse_qs

import aiohttp
import pytest
from dell_projector.api import (
    DellProjectorBusyError,
    DellProjectorClient,
    DellProjectorCommandNotSentError,
    DellProjectorNoReplyError,
    PowerState,
    ProjectorState,
)
from dell_projector.snmp import (
    OID_BRIGHTNESS,
    OID_LAMP_HOURS,
    OID_POWER,
    OID_POWER_REQUEST,
    OID_SOURCE,
    OID_VOLUME,
    POWER_COOLING,
    POWER_OFF,
)
from fake_projector import (
    BUSY,
    FIXTURES,
    FakeProjector,
)
from fake_snmp import FakeSnmp


def _client(
    port: int, session: aiohttp.ClientSession, **kwargs: object
) -> DellProjectorClient:
    kwargs.setdefault("snmp_timeout", 0.2)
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


def _lamp_on(fake: FakeProjector) -> None:
    fake.home = (FIXTURES / "home_on.htm").read_text(encoding="utf-8")
    fake.status = (FIXTURES / "status_on.htm").read_text(encoding="utf-8")
    fake.fields = {
        "PJSTATE": "1",
        "DSP_SOURCE": "119",
        "ERRORSTA": "",
        "PJSTATE2": "Lamp ON ",
        "LAMPHR": "1017 hr.",
        "Bright": "67",
        "Contrast": "62",
        "Volume": "19",
        "ecoMode": "27",
    }


async def test_snmp_brightness_does_not_post_the_form() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    agent = FakeSnmp()
    snmp_port = await agent.start()
    session, client, runner = await _open(fake, snmp_port=snmp_port)
    try:
        state = await client.async_poll(identity=True)
        assert client.snmp_active
        assert state.brightness == 67
        fake.posts.clear()
        state = await client.async_set_brightness(68)
        assert state.brightness == 68
        assert fake.posts == []
        assert agent.values[OID_BRIGHTNESS] == 68
    finally:
        await session.close()
        await runner.cleanup()
        agent.close()
        await client.async_close()


async def test_ignored_snmp_write_falls_back_to_the_form() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    agent = FakeSnmp()
    agent.ignore_sets = True
    snmp_port = await agent.start()
    session, client, runner = await _open(fake, snmp_port=snmp_port)
    try:
        await client.async_poll(identity=True)
        fake.posts.clear()
        await client.async_set_brightness(70)
        assert fake.posts
        assert "btnBright" in fake.posts[0]
    finally:
        await session.close()
        await runner.cleanup()
        agent.close()
        await client.async_close()


async def test_snmp_power_off_is_not_also_posted() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    agent = FakeSnmp()
    snmp_port = await agent.start()
    session, client, runner = await _open(fake, snmp_port=snmp_port)
    try:
        await client.async_poll(identity=True)
        fake.posts.clear()
        state = await client.async_power(False)
        assert fake.posts == []
        assert (OID_POWER_REQUEST, POWER_OFF) in agent.sets
        assert agent.values[OID_POWER] == POWER_COOLING
        assert state.power_state is PowerState.COOLING
        assert client.transition_pending
    finally:
        await session.close()
        await runner.cleanup()
        agent.close()
        await client.async_close()


async def test_snmp_power_timeout_does_not_send_a_second_command() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    agent = FakeSnmp()
    snmp_port = await agent.start()
    session, client, runner = await _open(fake, snmp_port=snmp_port)
    try:
        await client.async_poll(identity=True)
        await client.async_set_brightness(66)
        agent.drop = True
        state = await client.async_power(False)
        assert fake.posts == []
        assert client.transition_pending
        assert state.power_state is PowerState.COOLING
    finally:
        await session.close()
        await runner.cleanup()
        agent.close()
        await client.async_close()


async def test_other_models_stay_on_http() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    agent = FakeSnmp()
    agent.values["1.3.6.1.2.1.1.2.0"] = "1.3.6.1.4.1.674.10901.200.11"
    snmp_port = await agent.start()
    session, client, runner = await _open(fake, snmp_port=snmp_port)
    try:
        await client.async_poll(identity=True)
        assert client.snmp_active is False
        fake.posts.clear()
        await client.async_set_brightness(40)
        assert fake.posts
    finally:
        await session.close()
        await runner.cleanup()
        agent.close()
        await client.async_close()


async def test_snmp_loss_falls_back_to_http_polling() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    agent = FakeSnmp()
    snmp_port = await agent.start()
    session, client, runner = await _open(fake, snmp_port=snmp_port)
    try:
        await client.async_poll(identity=True)
        assert client.snmp_active
        agent.drop = True
        fake.log.clear()
        state = await client.async_poll()
        assert client.snmp_active is False
        assert ("GET", "/status.htm") in fake.log
        assert state.power_state is PowerState.ON
        agent.drop = False
        await client.async_poll()
        assert client.snmp_active is False
        client._snmp_retry_at = 0.0
        await client.async_poll()
        assert client.snmp_active
    finally:
        await session.close()
        await runner.cleanup()
        agent.close()
        await client.async_close()


async def _open_with_snmp(
    fake: FakeProjector, agent: FakeSnmp
) -> tuple[DellProjectorClient, object]:
    _lamp_on(fake)
    snmp_port = await agent.start()
    _session, client, runner = await _open(fake, snmp_port=snmp_port)
    await client.async_poll()
    fake.log.clear()
    return client, runner


async def test_snmp_poll_skips_the_pages() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        agent.gets.clear()
        agent.values[OID_SOURCE] = 6
        state = await client.async_poll()
        assert state.source_code == 118
        assert state.brightness == 67
        assert len(agent.gets) == 2
        assert fake.log == []
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_standby_poll_reads_only_the_power_state() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        # What the 7609WU reports in standby.
        agent.values[OID_POWER] = POWER_OFF
        agent.values[OID_LAMP_HOURS] = 0
        agent.values[OID_VOLUME] = 0
        agent.gets.clear()
        fake.home = (FIXTURES / "home_standby.htm").read_text(encoding="utf-8")
        fake.fields["PJSTATE2"] = "Standby "
        state = await client.async_poll()
        assert agent.gets == [[OID_POWER]]
        assert state.power_state is PowerState.STANDBY
        assert state.lamp_hours
        assert state.volume is None
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_lamp_change_over_snmp_reads_the_page() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        agent.values[OID_POWER] = POWER_COOLING
        fake.fields["PJSTATE2"] = "Cooling "
        state = await client.async_poll()
        assert state.power_state is PowerState.COOLING
        assert fake.log == [("GET", "/status.htm")]
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_stale_home_page_does_not_hide_the_end_of_cooling() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    _session, client, runner = await _open(fake)
    try:
        await client.async_poll()
        fake.fields["PJSTATE2"] = "Cooling "
        fake.home = fake.home.replace(">Power Saving ", ">Cooling ")
        state = await client.async_poll()
        assert state.power_state is PowerState.COOLING
        fake.fields["PJSTATE2"] = "Standby "
        state = await client.async_poll()
        assert state.power_state is PowerState.STANDBY
    finally:
        await client.async_close()
        await runner.cleanup()


async def test_page_wins_when_snmp_disagrees_about_the_lamp() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        agent.values[OID_POWER] = POWER_OFF
        fake.fields["PJSTATE2"] = "Cooling "
        fake.home = (FIXTURES / "home_standby.htm").read_text(encoding="utf-8")
        fake.home = fake.home.replace(">Standby ", ">Cooling ")
        for _ in range(2):
            state = await client.async_poll()
            assert state.power_state is PowerState.COOLING
        with pytest.raises(DellProjectorBusyError):
            await client.async_power(True)
        assert agent.sets == []
        assert fake.posts == []
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_silent_web_server_does_not_fail_an_snmp_poll() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        fake.fail_reads = True
        client._last_http -= 60
        agent.values[OID_SOURCE] = 6
        state = await client.async_poll()
        assert state.source_code == 118
        assert state.brightness == 67
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_wrong_write_community_uses_the_web_for_everything() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    agent.write_community = "secret"
    client, runner = await _open_with_snmp(fake, agent)
    try:
        await client.async_power(False)
        assert len(fake.posts) == 1
        assert "PowerOff" in fake.posts[0]
        assert client.snmp_active
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_refused_power_command_uses_the_web() -> None:
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        await client.async_set_brightness(66)
        agent.refuse_sets = True
        await client.async_power(False)
        assert len(fake.posts) == 1
        assert client.transition_pending
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_source_without_a_signal_needs_a_live_input_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("dell_projector.api._SOURCE_SETTLE_SECONDS", 0.5)
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        agent.source_reads_zero = True
        state = await client.async_set_source(120)
        assert state.source_code == 120
        assert fake.posts == []
        state = await client.async_poll()
        assert state.source_code is None
        await client.async_set_source(118)
        assert "PrjSRC=118" in fake.posts[0]
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_setting_waits_for_a_source_change_to_settle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("dell_projector.api._SOURCE_HOLD_SECONDS", 0.5)
    fake = FakeProjector()
    agent = FakeSnmp()
    client, runner = await _open_with_snmp(fake, agent)
    try:
        started = time.monotonic()
        await client.async_set_source(118)
        await client.async_set_brightness(66)
        assert time.monotonic() - started >= 0.5
        started = time.monotonic()
        await client.async_set_brightness(67)
        assert time.monotonic() - started < 0.4
        assert [oid for oid, _value in agent.sets] == [
            OID_SOURCE,
            OID_BRIGHTNESS,
            OID_BRIGHTNESS,
        ]
    finally:
        await client.async_close()
        await runner.cleanup()
        agent.close()


async def test_stalled_page_read_is_repeated_but_a_post_is_not() -> None:
    fake = FakeProjector()
    _lamp_on(fake)
    _session, client, runner = await _open(fake)
    try:
        await client.async_poll()
        fake.log.clear()
        fake.stall_next = True
        await client.async_poll()
        assert fake.log == [("GET", "/status.htm")] * 2
        fake.log.clear()
        fake.stall_next = True
        with pytest.raises(DellProjectorNoReplyError):
            await client.async_set_volume(5)
        assert fake.log == [("POST", "/tgi/status.tgi")]
    finally:
        await client.async_close()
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
