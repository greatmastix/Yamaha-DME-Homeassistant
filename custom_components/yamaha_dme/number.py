"""Number entities: levels, frequencies and other continuous parameters."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DmeEntity, setup_platform_entities
from .params import CONTROL_NUMBER, UNIT_DB


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up number entities."""
    setup_platform_entities(hass, entry, async_add_entities, CONTROL_NUMBER, DmeNumber)


class DmeNumber(DmeEntity, NumberEntity):
    """A numeric DME parameter."""

    def __init__(self, *args) -> None:
        """Initialize."""
        super().__init__(*args)
        spec = self.spec
        self._attr_native_min_value = spec.min
        self._attr_native_max_value = spec.max
        self._attr_native_step = spec.step
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_mode = NumberMode.SLIDER if spec.unit == UNIT_DB else NumberMode.BOX

    @property
    def native_value(self) -> float | None:
        """Return the current value."""
        return None if self.raw is None else self.spec.raw_to_native(self.raw)

    async def async_set_native_value(self, value: float) -> None:
        """Send a new value."""
        await self.hub.async_set(self.spec, self.spec.native_to_raw(value))
