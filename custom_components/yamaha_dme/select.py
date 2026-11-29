"""Select entities: stepped parameters such as a source selector position."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DmeEntity, setup_platform_entities
from .params import CONTROL_SELECT


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up select entities."""
    setup_platform_entities(hass, entry, async_add_entities, CONTROL_SELECT, DmeSelect)


class DmeSelect(DmeEntity, SelectEntity):
    """A stepped DME parameter shown as a list of options."""

    def __init__(self, *args) -> None:
        """Initialize."""
        super().__init__(*args)
        self._attr_options = self.spec.options()

    @property
    def current_option(self) -> str | None:
        """Return the selected option."""
        return None if self.raw is None else self.spec.option_for_raw(self.raw)

    async def async_select_option(self, option: str) -> None:
        """Send the selected option."""
        await self.hub.async_set(self.spec, self.spec.raw_for_option(option))
