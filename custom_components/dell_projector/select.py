"""Select entities for the Dell projector integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import DellProjectorClient, ProjectorState
from .const import (
    ASPECT_CODES,
    ASPECT_NAMES_TO_CODES,
    POWER_SAVING_CODES,
    POWER_SAVING_NAMES_TO_CODES,
    PROJECTION_MODE_CODES,
    PROJECTION_MODE_NAMES_TO_CODES,
    SOURCE_CODES,
    SOURCE_NAMES_TO_CODES,
    VIDEO_MODE_CODES,
    VIDEO_MODE_NAMES_TO_CODES,
)
from .coordinator import DellProjectorConfigEntry, DellProjectorCoordinator
from .entity import DellProjectorEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class DellProjectorSelectDescription(SelectEntityDescription):
    """Describes a Dell projector select."""

    current_fn: Callable[[ProjectorState], int | None]
    code_map: dict[int, str]
    name_map: dict[str, int]
    select_fn: Callable[[DellProjectorClient, int], Awaitable[ProjectorState]]
    options_fn: Callable[[ProjectorState], tuple[tuple[int, str], ...]]
    requires_ready: bool = False
    # Standby leaves these unset. Hide the entity instead of showing a placeholder.
    requires_known: bool = False


SELECTS: tuple[DellProjectorSelectDescription, ...] = (
    DellProjectorSelectDescription(
        key="source",
        translation_key="source",
        current_fn=lambda state: state.source_code,
        code_map=SOURCE_CODES,
        name_map=SOURCE_NAMES_TO_CODES,
        options_fn=lambda state: state.source_options,
        select_fn=lambda client, code: client.async_set_source(code),
        requires_ready=True,
    ),
    DellProjectorSelectDescription(
        key="video_mode",
        translation_key="video_mode",
        current_fn=lambda state: state.video_mode,
        code_map=VIDEO_MODE_CODES,
        name_map=VIDEO_MODE_NAMES_TO_CODES,
        options_fn=lambda state: state.video_mode_options,
        select_fn=lambda client, code: client.async_set_video_mode(code),
        requires_ready=True,
    ),
    DellProjectorSelectDescription(
        key="aspect_ratio",
        translation_key="aspect_ratio",
        current_fn=lambda state: state.aspect,
        code_map=ASPECT_CODES,
        name_map=ASPECT_NAMES_TO_CODES,
        options_fn=lambda _state: (),
        select_fn=lambda client, code: client.async_set_aspect(code),
        requires_ready=True,
    ),
    DellProjectorSelectDescription(
        key="projection_mode",
        translation_key="projection_mode",
        entity_category=EntityCategory.CONFIG,
        current_fn=lambda state: state.projection_mode,
        code_map=PROJECTION_MODE_CODES,
        name_map=PROJECTION_MODE_NAMES_TO_CODES,
        options_fn=lambda state: state.projection_mode_options,
        select_fn=lambda client, code: client.async_set_projection_mode(code),
        requires_known=True,
    ),
    DellProjectorSelectDescription(
        key="power_saving",
        translation_key="power_saving",
        entity_category=EntityCategory.CONFIG,
        current_fn=lambda state: state.power_saving,
        code_map=POWER_SAVING_CODES,
        name_map=POWER_SAVING_NAMES_TO_CODES,
        options_fn=lambda state: state.power_saving_options,
        select_fn=lambda client, code: client.async_set_power_saving(code),
        requires_known=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DellProjectorConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up selects."""
    coordinator = entry.runtime_data
    async_add_entities(
        DellProjectorSelect(coordinator, description) for description in SELECTS
    )


class DellProjectorSelect(DellProjectorEntity, SelectEntity):
    """A projector select."""

    entity_description: DellProjectorSelectDescription

    def __init__(
        self,
        coordinator: DellProjectorCoordinator,
        description: DellProjectorSelectDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._requires_ready = description.requires_ready

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        if self.entity_description.requires_known:
            return self.current_option is not None
        return True

    @property
    def options(self) -> list[str]:
        """Known names for the codes this projector's form actually offers."""
        names: list[str] = []
        for code, label in self.entity_description.options_fn(self.coordinator.data):
            if code in self.entity_description.code_map:
                names.append(self.entity_description.code_map[code])
            elif label:
                names.append(label)
        return names or list(self.entity_description.code_map.values())

    @property
    def current_option(self) -> str | None:
        code = self.entity_description.current_fn(self.coordinator.data)
        if code is None:
            return None
        known = self.entity_description.code_map.get(code)
        if known is not None:
            return known
        for offered, label in self.entity_description.options_fn(self.coordinator.data):
            if offered == code and label:
                return label
        return None

    async def async_select_option(self, option: str) -> None:
        code = self.entity_description.name_map.get(option)
        if code is None:
            for offered, label in self.entity_description.options_fn(
                self.coordinator.data
            ):
                if label == option:
                    code = offered
                    break
        if code is None:
            return
        chosen = code
        await self.coordinator.async_execute(
            lambda client: self.entity_description.select_fn(client, chosen)
        )
