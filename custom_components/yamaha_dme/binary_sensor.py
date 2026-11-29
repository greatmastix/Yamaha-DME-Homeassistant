"""Binary sensors: the Audio Detector reports "Over" (1) while above its threshold."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DmeEntity, setup_platform_entities
from .params import CONTROL_BINARY_SENSOR
from .protocol import METER_OVER_RAW


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up binary sensor entities."""
    setup_platform_entities(hass, entry, async_add_entities, CONTROL_BINARY_SENSOR, DmeDetector)


class DmeDetector(DmeEntity, BinarySensorEntity):
    """On while any channel of the meter reads "Over"."""

    @property
    def is_on(self) -> bool | None:
        """Return True if the threshold is exceeded."""
        if self.raw is None:
            return None
        return any(level >= METER_OVER_RAW for level in self.raw)
