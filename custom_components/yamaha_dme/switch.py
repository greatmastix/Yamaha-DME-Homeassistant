"""Switch entities: on/off parameters (raw value 1 = on, 0 = off)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DmeEntity, setup_platform_entities
from .params import CONTROL_SWITCH


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up switch entities."""
    setup_platform_entities(hass, entry, async_add_entities, CONTROL_SWITCH, DmeSwitch)


class DmeSwitch(DmeEntity, SwitchEntity):
    """An on/off DME parameter."""

    @property
    def is_on(self) -> bool | None:
        """Return True if on."""
        return None if self.raw is None else self.raw != 0

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        await self.hub.async_set(self.spec, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self.hub.async_set(self.spec, 0)
