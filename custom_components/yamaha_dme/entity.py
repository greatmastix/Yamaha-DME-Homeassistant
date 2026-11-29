"""Base entity for DME parameters."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .hub import DmeHub
from .params import ParameterSpec


class DmeEntity(Entity):
    """One row of the Remote Control Setup List."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: DmeHub, entry: ConfigEntry, spec: ParameterSpec) -> None:
        """Initialize."""
        self.hub = hub
        self.spec = spec
        self._attr_name = spec.name
        self._attr_unique_id = f"{entry.entry_id}_{spec.index}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Yamaha",
            model="DME",
        )
        self._attr_extra_state_attributes = {"index": spec.index, "parameter": spec.parameter}

    @property
    def raw(self) -> Any:
        """Return the last raw value received from the DME."""
        return self.hub.values.get(self.spec.index)

    @property
    def available(self) -> bool:
        """Available once the DME answers and the value is known."""
        return self.hub.available and self.raw is not None

    async def async_added_to_hass(self) -> None:
        """Subscribe to value updates."""
        self.async_on_remove(self.hub.subscribe(self.spec.index, self._handle_update))

    def _handle_update(self) -> None:
        """Write the new state (overridden by meters to limit writes)."""
        self.async_write_ha_state()


def setup_platform_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    control: str,
    entity_class: type[DmeEntity],
) -> None:
    """Add one entity per row whose control matches this platform."""
    hub: DmeHub = entry.runtime_data
    async_add_entities(
        entity_class(hub, entry, spec) for spec in hub.specs if spec.control == control
    )
