"""Keeps the state of all configured DME parameters and pushes it to entities."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from . import protocol
from .client import DmeClient, DmeError
from .const import METER_CYCLE_MS
from .params import ParameterSpec

_LOGGER = logging.getLogger(__name__)


class DmeHub:
    """Bridges the protocol client and the entities.

    ``values`` holds the last raw value per index: an int for parameters and a
    tuple of channel levels for level meters. The DME pushes every change, so
    there is no polling; a full read happens only after (re)connecting and
    after a scene recall.
    """

    def __init__(self, hass: HomeAssistant, client: DmeClient, specs: list[ParameterSpec]) -> None:
        """Initialize."""
        self.hass = hass
        self.client = client
        self.specs = specs
        self.values: dict[int, Any] = {}
        self._listeners: defaultdict[int, list[Callable[[], None]]] = defaultdict(list)
        self._sync_task: asyncio.Task[None] | None = None
        client.add_notification_listener(self._on_notification)
        client.add_availability_listener(self._on_availability)

    @property
    def available(self) -> bool:
        """Return True while the DME answers."""
        return self.client.available

    async def async_start(self) -> None:
        """Start connecting in the background; never blocks HA startup."""
        await self.client.start()

    async def async_stop(self) -> None:
        """Stop meters and close the connection."""
        if self._sync_task:
            self._sync_task.cancel()
        if self.client.available:
            for spec in self.specs:
                if spec.is_meter:
                    await self._send(protocol.stop_cyclic_meter(spec.index))
        await self.client.stop()

    @callback
    def subscribe(self, index: int, update: Callable[[], None]) -> Callable[[], None]:
        """Call ``update`` whenever the value at ``index`` or availability changes."""
        self._listeners[index].append(update)
        return lambda: self._listeners[index].remove(update)

    async def async_set(self, spec: ParameterSpec, raw: int) -> None:
        """Send a new value; rapid changes to the same index are coalesced."""
        try:
            await self.client.send(
                protocol.set_parameter(spec.index, raw, curve=spec.curve), coalesce=True
            )
        except DmeError as err:
            raise HomeAssistantError(f"Setting {spec.name} failed: {err}") from err
        finally:
            # Always refresh, so the UI snaps to the DME's value even when the
            # DME clamped the request or rejected it and the value didn't change.
            self._notify(spec.index)

    # ------------------------------------------------------------ internals

    def _notify(self, index: int | None = None) -> None:
        indices = [index] if index is not None else list(self._listeners)
        for idx in indices:
            for update in self._listeners.get(idx, ()):
                update()

    def _on_notification(self, note: protocol.Notification) -> None:
        if note.kind in (protocol.NOTIFY_PRM, protocol.NOTIFY_VOL):
            value: Any = note.value
        elif note.kind == protocol.NOTIFY_MTR:
            value = note.current
        elif note.kind == protocol.NOTIFY_SCN:
            # A scene changes many parameters without notifying each one.
            self._start_sync()
            return
        else:
            return
        if self.values.get(note.index) != value:
            self.values[note.index] = value
            self._notify(note.index)

    def _on_availability(self, available: bool) -> None:
        self._notify()
        if available:
            self._start_sync()

    def _start_sync(self) -> None:
        if self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()
        self._sync_task = self.hass.async_create_background_task(
            self._sync(), "yamaha_dme_sync"
        )

    async def _sync(self) -> None:
        """Read every parameter and (re)start the level meters."""
        meters = [s for s in self.specs if s.is_meter]
        if meters:
            await self._send(protocol.set_meter_cycle(METER_CYCLE_MS))
        for spec in self.specs:
            if spec.is_meter:
                await self._send(protocol.start_cyclic_meter(spec.index))
            else:
                await self._send(protocol.get_parameter(spec.index, curve=spec.curve))

    async def _send(self, command: protocol.Command) -> None:
        try:
            await self.client.send(command)
        except DmeError as err:
            _LOGGER.debug("%s failed: %s", command, err)
