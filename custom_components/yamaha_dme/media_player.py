"""Media player entities: a level parameter exposed as a volume control.

Volume 0..1 maps linearly onto Min..Max (in dB). Curve table faders map onto
the fader position 0..1023 instead, which follows the DME's own fader taper.
"""

from __future__ import annotations

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import DmeEntity, setup_platform_entities
from .params import CONTROL_MEDIA_PLAYER, CURVE_MAX_POSITION


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up media player entities."""
    setup_platform_entities(hass, entry, async_add_entities, CONTROL_MEDIA_PLAYER, DmeVolume)


class DmeVolume(DmeEntity, MediaPlayerEntity):
    """A DME level parameter as a media player volume."""

    _attr_state = MediaPlayerState.ON
    _attr_supported_features = MediaPlayerEntityFeature.VOLUME_SET | MediaPlayerEntityFeature.VOLUME_STEP

    def __init__(self, *args) -> None:
        """Initialize."""
        super().__init__(*args)
        spec = self.spec
        self._range = spec.max - spec.min
        if spec.step_size and not spec.curve:
            self._attr_volume_step = spec.step_size / self._range

    @property
    def volume_level(self) -> float | None:
        """Return the volume between 0 and 1."""
        if self.raw is None:
            return None
        if self.spec.curve:
            return self.raw / CURVE_MAX_POSITION
        level = (self.spec.raw_to_native(self.raw) - self.spec.min) / self._range
        return min(1.0, max(0.0, level))

    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume between 0 and 1."""
        if self.spec.curve:
            raw = round(volume * CURVE_MAX_POSITION)
        else:
            raw = self.spec.native_to_raw(self.spec.min + volume * self._range)
        await self.hub.async_set(self.spec, raw)
