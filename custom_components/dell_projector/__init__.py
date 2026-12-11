"""The Dell Projector Network Interface integration."""

from __future__ import annotations

import aiohttp
from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant

from .api import DellProjectorClient
from .coordinator import DellProjectorConfigEntry, DellProjectorCoordinator

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(
    hass: HomeAssistant, entry: DellProjectorConfigEntry
) -> bool:
    """Set up Dell Projector Network Interface from a config entry."""
    # A private session, not the shared Home Assistant one. The shared session
    # is cached without regard to cookie_jar, and aiohttp refuses cookies from
    # bare IP addresses. The client tracks the ATOP cookie itself.
    session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
    client = DellProjectorClient(
        entry.data[CONF_HOST],
        session,
        password=entry.data.get(CONF_PASSWORD),
    )
    coordinator = DellProjectorCoordinator(hass, entry, client)

    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await client.async_close()
        raise
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: DellProjectorConfigEntry
) -> bool:
    """Unload a config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.client.async_close()
    return True
