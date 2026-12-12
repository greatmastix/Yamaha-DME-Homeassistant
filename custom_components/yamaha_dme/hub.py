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
from .const import MAX_RESPONSE_TIME, METER_CYCLE_MS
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
        self._meter_cycle = METER_CYCLE_MS
        self._meter_cycle_limit = 0  # fastest rate the DME keeps up with, once known
        self._meter_watch: asyncio.Task[None] | None = None
        self._meter_readings = 0  # received since the watch last looked
        self._meter_subscribers: list[tuple[int, int, Callable[[protocol.Notification], None]]] = []
        self._meter_stored: dict[int, float] = {}  # time of the last meter value given to entities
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
        for task in (self._sync_task, self._meter_watch):
            if task:
                task.cancel()
        if self.client.available:
            await self._stop_meters()
        await self.client.stop()

    @callback
    def subscribe(self, index: int, update: Callable[[], None]) -> Callable[[], None]:
        """Call ``update`` whenever the value at ``index`` or availability changes."""
        self._listeners[index].append(update)
        return lambda: self._listeners[index].remove(update)

    @callback
    def subscribe_meter(
        self, index: int, cycle_ms: int, update: Callable[[protocol.Notification], None]
    ) -> Callable[[], None]:
        """Call ``update`` with every reading of a meter, at least every ``cycle_ms``."""
        subscriber = (index, cycle_ms, update)
        self._meter_subscribers.append(subscriber)
        self._update_meter_cycle()

        @callback
        def unsubscribe() -> None:
            self._meter_subscribers.remove(subscriber)
            self._update_meter_cycle()

        return unsubscribe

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
            self._meter_readings += 1
            for index, _, update in self._meter_subscribers:
                if index == note.index:
                    update(note)
            # Entities stay at their normal rate while a card asks for a faster one.
            now = self.hass.loop.time()
            if (
                self._meter_cycle < METER_CYCLE_MS
                and now - self._meter_stored.get(note.index, 0) < METER_CYCLE_MS / 1000
            ):
                return
            self._meter_stored[note.index] = now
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
            self._meter_cycle_limit = 0
            self._start_sync()

    def _start_sync(self) -> None:
        if self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()
        self._sync_task = self.hass.async_create_background_task(
            self._sync(), "yamaha_dme_sync"
        )

    async def _sync(self) -> None:
        """Read every parameter and (re)start the level meters."""
        # Meters may still run at a fast rate from before a restart and delay all replies.
        await self._stop_meters()
        for spec in self.specs:
            if not spec.is_meter:
                await self._send(protocol.get_parameter(spec.index, curve=spec.curve))
        await self._start_meters()

    async def _stop_meters(self) -> None:
        meters = [s for s in self.specs if s.is_meter]
        if meters:
            # Slowing all of them first keeps the DME's send queue from refilling.
            await self._send(protocol.set_meter_cycle(METER_CYCLE_MS))
        for spec in meters:
            await self._send(protocol.stop_cyclic_meter(spec.index))

    async def _start_meters(self) -> None:
        meters = [s for s in self.specs if s.is_meter]
        if meters:
            await self._send(protocol.set_meter_cycle(self._meter_cycle))
        for spec in meters:
            await self._send(protocol.start_cyclic_meter(spec.index))

    def _update_meter_cycle(self) -> None:
        """Use the fastest rate any card asks for, as far as the DME keeps up."""
        cycle = min([METER_CYCLE_MS, *(cycle for _, cycle, _ in self._meter_subscribers)])
        cycle = min(METER_CYCLE_MS, max(cycle, self._meter_cycle_limit))
        if cycle != self._meter_cycle:
            self._meter_cycle = cycle
            if self.available:
                self.hass.async_create_background_task(self._start_meters(), "yamaha_dme_meters")
        if cycle < METER_CYCLE_MS and (self._meter_watch is None or self._meter_watch.done()):
            self._meter_watch = self.hass.async_create_background_task(
                self._watch_meters(), "yamaha_dme_meter_watch"
            )

    async def _watch_meters(self) -> None:
        """Slow down fast meters if the DME answers late, as levels are then late too."""
        meter_count = sum(s.is_meter for s in self.specs)
        while self._meter_cycle < METER_CYCLE_MS:
            self._meter_readings = 0
            cycle = self._meter_cycle
            start = self.hass.loop.time()
            await asyncio.sleep(1)
            await self._send(protocol.get_current_scene())
            if not self.available or self.client.response_time <= MAX_RESPONSE_TIME:
                continue
            if cycle != self._meter_cycle:
                continue  # a card was opened or closed meanwhile, so measure again
            # With a full queue, readings arrive as fast as the DME can send them.
            # Stay 20% below that. Stopping the meters first empties the queue.
            elapsed_ms = (self.hass.loop.time() - start) * 1000
            sustainable = 1.25 * meter_count * elapsed_ms / max(1, self._meter_readings)
            self._meter_cycle_limit = round(max(sustainable, cycle * 1.25))
            await self._stop_meters()
            self._meter_cycle = 0  # makes sure that the meters are started again
            self._update_meter_cycle()
            _LOGGER.debug("Meters were late, now every %d ms", self._meter_cycle)

    async def _send(self, command: protocol.Command) -> None:
        try:
            await self.client.send(command)
        except DmeError as err:
            _LOGGER.debug("%s failed: %s", command, err)
