"""Switch entities for the Dell projector integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import DellProjectorClient, ProjectorState
from .coordinator import DellProjectorConfigEntry, DellProjectorCoordinator
from .entity import DellProjectorEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class DellProjectorSwitchDescription(SwitchEntityDescription):
    """Describes a Dell projector switch."""

    is_on_fn: Callable[[ProjectorState], bool | None]
    turn_on_fn: Callable[[DellProjectorClient], Awaitable[ProjectorState]]
    turn_off_fn: Callable[[DellProjectorClient], Awaitable[ProjectorState]]
    requires_ready: bool = False
    # Unavailable while the firmware has no real value (standby placeholders).
    requires_known: bool = False


SWITCHES: tuple[DellProjectorSwitchDescription, ...] = (
    DellProjectorSwitchDescription(
        key="power",
        translation_key="power",
        device_class=SwitchDeviceClass.SWITCH,
        is_on_fn=lambda state: state.is_on,
        turn_on_fn=lambda client: client.async_power(True),
        turn_off_fn=lambda client: client.async_power(False),
    ),
    DellProjectorSwitchDescription(
        key="blank_screen",
        translation_key="blank_screen",
        device_class=SwitchDeviceClass.SWITCH,
        is_on_fn=lambda state: state.blank_screen,
        turn_on_fn=lambda client: client.async_set_blank_screen(True),
        turn_off_fn=lambda client: client.async_set_blank_screen(False),
        requires_ready=True,
    ),
    DellProjectorSwitchDescription(
        key="eco_mode",
        translation_key="eco_mode",
        device_class=SwitchDeviceClass.SWITCH,
        is_on_fn=lambda state: state.eco_mode,
        turn_on_fn=lambda client: client.async_set_eco_mode(True),
        turn_off_fn=lambda client: client.async_set_eco_mode(False),
        requires_known=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DellProjectorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up switches."""
    coordinator = entry.runtime_data
    async_add_entities(
        DellProjectorSwitch(coordinator, description) for description in SWITCHES
    )


class DellProjectorSwitch(DellProjectorEntity, SwitchEntity):
    """A projector switch."""

    entity_description: DellProjectorSwitchDescription

    def __init__(
        self,
        coordinator: DellProjectorCoordinator,
        description: DellProjectorSwitchDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._requires_ready = description.requires_ready

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        if self.entity_description.requires_known:
            return self.is_on is not None
        return True

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.is_on_fn(self.coordinator.data)

    async def async_turn_on(self, **kwargs: object) -> None:
        await self.coordinator.async_execute(self.entity_description.turn_on_fn)

    async def async_turn_off(self, **kwargs: object) -> None:
        await self.coordinator.async_execute(self.entity_description.turn_off_fn)
