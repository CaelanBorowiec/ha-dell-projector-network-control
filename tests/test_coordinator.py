"""Coordinator behavior with the fake projector standing in for the device."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from fake_projector import FakeProjector
from fake_snmp import FakeSnmp
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dell_projector.api import (
    DellProjectorClient,
    PowerState,
)
from custom_components.dell_projector.const import (
    DOMAIN,
    FAST_SCAN_INTERVAL_SECONDS,
    SNMP_SCAN_INTERVAL_SECONDS,
)
from custom_components.dell_projector.snmp import OID_BRIGHTNESS


async def _setup(hass, fake: FakeProjector, agent: FakeSnmp | None = None):
    _runner, port = await fake.start()
    snmp_port = await agent.start() if agent is not None else 161

    def factory(host, session, password=None, **kwargs):
        return DellProjectorClient(
            host,
            session,
            password,
            port=port,
            read_timeout=0.4,
            snmp_port=snmp_port,
            snmp_timeout=0.2,
        )

    with patch(
        "custom_components.dell_projector.DellProjectorClient",
        factory,
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_HOST: "127.0.0.1", CONF_PASSWORD: None},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry, _runner


async def test_setup_reads_each_page_once_and_commands_do_not_poll(
    hass, enable_custom_integrations
) -> None:
    fake = FakeProjector()
    entry, runner = await _setup(hass, fake)
    try:
        assert fake.log.count(("GET", "/home.htm")) == 1
        assert fake.log.count(("GET", "/status.htm")) == 1
        before = len(fake.log)
        await entry.runtime_data.async_execute(
            lambda client: client.async_set_volume(4)
        )
        extra = fake.log[before:]
        assert extra == [("POST", "/tgi/status.tgi")]
        assert entry.runtime_data.last_update_success
    finally:
        await runner.cleanup()


async def test_cooling_speeds_up_polling(hass, enable_custom_integrations) -> None:
    fake = FakeProjector()
    entry, runner = await _setup(hass, fake)
    try:
        fake.home = fake.home.replace(">Standby </font>", ">Cooling </font>", 1)
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert entry.runtime_data.data.power_state is PowerState.COOLING
        assert entry.runtime_data.update_interval == timedelta(
            seconds=FAST_SCAN_INTERVAL_SECONDS
        )
    finally:
        await runner.cleanup()


async def test_device_goes_unavailable_after_three_failures(
    hass, enable_custom_integrations
) -> None:
    fake = FakeProjector()
    entry, runner = await _setup(hass, fake)
    try:
        fake.fail_reads = True
        for _ in range(2):
            await entry.runtime_data.async_refresh()
            assert entry.runtime_data.last_update_success
        await entry.runtime_data.async_refresh()
        assert entry.runtime_data.last_update_success is False
    finally:
        await runner.cleanup()


async def test_snmp_setup_polls_every_ten_seconds(
    hass, enable_custom_integrations
) -> None:
    fake = FakeProjector()
    fake.home = fake.home.replace(">Standby </font>", ">Lamp ON </font>", 1)
    agent = FakeSnmp()
    entry, runner = await _setup(hass, fake, agent)
    try:
        assert entry.runtime_data.client.snmp_active
        assert entry.runtime_data.update_interval == timedelta(
            seconds=SNMP_SCAN_INTERVAL_SECONDS
        )
        fake.posts.clear()
        await entry.runtime_data.async_execute(
            lambda client: client.async_set_brightness(40)
        )
        assert fake.posts == []
        assert agent.values[OID_BRIGHTNESS] == 40
    finally:
        agent.close()
        await runner.cleanup()
