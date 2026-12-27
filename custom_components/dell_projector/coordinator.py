"""Data update coordinator for the Dell projector integration."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    CONTROLS_READY,
    DellProjectorAuthError,
    DellProjectorBusyError,
    DellProjectorClient,
    DellProjectorError,
    PowerState,
    ProjectorState,
)
from .const import (
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOMAIN,
    FAST_SCAN_INTERVAL_SECONDS,
    HOME_REFRESH_EVERY_N_POLLS,
    POLL_FAILURES_BEFORE_UNAVAILABLE,
    SNMP_SCAN_INTERVAL_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

type DellProjectorConfigEntry = ConfigEntry[DellProjectorCoordinator]


class DellProjectorCoordinator(DataUpdateCoordinator[ProjectorState]):
    """Poll the projector and publish command results without a second fetch."""

    config_entry: DellProjectorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DellProjectorConfigEntry,
        client: DellProjectorClient,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {client.host}",
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS),
        )
        self.client = client
        self._poll_count = 0
        self._failures = 0

    async def _async_update_data(self) -> ProjectorState:
        self._poll_count += 1
        # The client's first poll already reads both pages. Later, refresh the
        # slow identity page only occasionally, and only while it is worth it.
        every = HOME_REFRESH_EVERY_N_POLLS
        if self.client.snmp_active:
            every *= DEFAULT_SCAN_INTERVAL_SECONDS // SNMP_SCAN_INTERVAL_SECONDS
        identity = self.data is not None and (
            self.data.power_state in CONTROLS_READY and self._poll_count % every == 0
        )
        try:
            state = await self.client.async_poll(identity=identity)
        except DellProjectorAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DellProjectorError as err:
            self._failures += 1
            if (
                self.data is not None
                and self._failures < POLL_FAILURES_BEFORE_UNAVAILABLE
            ):
                _LOGGER.debug(
                    "Poll failed for %s (%s/%s), keeping last state: %s",
                    self.client.host,
                    self._failures,
                    POLL_FAILURES_BEFORE_UNAVAILABLE,
                    err,
                )
                return self.data
            raise UpdateFailed(str(err)) from err
        self._failures = 0
        self._set_interval(state)
        return state

    def _set_interval(self, state: ProjectorState) -> None:
        if self.client.snmp_active:
            interval = timedelta(seconds=SNMP_SCAN_INTERVAL_SECONDS)
        else:
            fast = (
                state.power_state
                in {
                    PowerState.WARMING_UP,
                    PowerState.COOLING,
                }
                or self.client.transition_pending
            )
            interval = timedelta(
                seconds=FAST_SCAN_INTERVAL_SECONDS
                if fast
                else DEFAULT_SCAN_INTERVAL_SECONDS
            )
        if self.update_interval != interval:
            self.update_interval = interval

    async def async_execute(
        self,
        action: Callable[[DellProjectorClient], Awaitable[ProjectorState]],
    ) -> None:
        """Run a client action and publish the state it returns."""
        try:
            state = await action(self.client)
        except DellProjectorAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise ConfigEntryAuthFailed(str(err)) from err
        except DellProjectorBusyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="projector_busy",
            ) from err
        except DellProjectorError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self._failures = 0
        self._set_interval(state)
        self.async_set_updated_data(state)
