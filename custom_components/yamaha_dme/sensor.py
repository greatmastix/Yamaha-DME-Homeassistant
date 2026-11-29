"""Sensor entities: level meters (loudest channel, rounded to 1 dB)."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DmeEntity, setup_platform_entities
from .params import CONTROL_SENSOR, UNIT_DB
from .protocol import meter_to_db


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up sensor entities."""
    setup_platform_entities(hass, entry, async_add_entities, CONTROL_SENSOR, DmeMeter)


class DmeMeter(DmeEntity, SensorEntity):
    """A level meter; the DME sends a new reading every 0.5 s."""

    _attr_native_unit_of_measurement = UNIT_DB
    _attr_state_class = SensorStateClass.MEASUREMENT
    _last_written: tuple[bool, int | None] | None = None

    @property
    def native_value(self) -> int | None:
        """Return the loudest channel in whole dB (None for -inf)."""
        if not self.raw:
            return None
        level = meter_to_db(max(self.raw))
        return None if level is None else round(level)

    def _handle_update(self) -> None:
        """Skip writes when the rounded level has not changed."""
        state = (self.available, self.native_value)
        if state != self._last_written:
            self._last_written = state
            self.async_write_ha_state()
