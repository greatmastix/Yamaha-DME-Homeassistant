"""Asyncio client for the Yamaha DME remote control protocol.

Independent of Home Assistant. The transport is supplied as a coroutine
factory returning an ``(asyncio.StreamReader, writer)`` pair, so the same
client works for a local serial port, a ser2net TCP bridge or a test double.

Behaviour required by the spec / Yamaha FAQ:
* one command in flight at a time, ACK is ``<CMD> OK`` (+ data line) or ``<CMD> ERR``
* at least ~60 ms between commands, the DME has a small receive buffer
* commands sent while a scene recall is running are silently ignored, so a
  missing ACK is retried once
* there is no keepalive command; ``GCS 0`` is used as a heartbeat
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import time
from typing import Any, Protocol

from .protocol import (
    Ack,
    Command,
    DmeProtocolError,
    Notification,
    get_current_scene,
    parse_line,
)

_LOGGER = logging.getLogger(__name__)


class WriterLike(Protocol):
    """Subset of asyncio.StreamWriter used by the client."""

    def write(self, data: bytes) -> Any:
        """Write bytes."""

    async def drain(self) -> None:
        """Flush."""

    def close(self) -> None:
        """Close."""

    async def wait_closed(self) -> None:
        """Wait until closed."""


ConnectFactory = Callable[[], Awaitable[tuple[asyncio.StreamReader, WriterLike]]]
NotificationListener = Callable[[Notification], None]
AvailabilityListener = Callable[[bool], None]


class DmeError(Exception):
    """Base error."""


class DmeNotConnectedError(DmeError):
    """The transport is not open."""


class DmeTimeoutError(DmeError):
    """The DME did not answer."""


class DmeCommandError(DmeError):
    """The DME answered ``<CMD> ERR``."""


@dataclass(slots=True)
class _Pending:
    command: Command
    futures: list[asyncio.Future[Notification | None]]
    coalesce: bool
    retries: int
    timeout: float

    @property
    def coalesce_key(self) -> tuple[str, tuple[str, ...]]:
        # Same command name and same index (args[1]) -> later value wins.
        return (self.command.name, self.command.args[:2])


@dataclass(slots=True)
class _InFlight:
    command: Command
    ack: asyncio.Future[bool] = field(default_factory=asyncio.Future)
    data: asyncio.Future[Notification] = field(default_factory=asyncio.Future)


SLOW_COMMANDS = frozenset({"RSC", "RRSC"})


class DmeClient:
    """Connection manager and request/response matcher."""

    def __init__(
        self,
        connect: ConnectFactory,
        *,
        command_interval: float = 0.07,
        reply_timeout: float = 1.5,
        scene_timeout: float = 15.0,
        heartbeat_interval: float = 15.0,
        reconnect_delay: float = 5.0,
        failures_before_unavailable: int = 2,
    ) -> None:
        """Initialize the client."""
        self._connect = connect
        self.command_interval = command_interval
        self.response_time = 0.0  # seconds the DME took to acknowledge the last command
        self.reply_timeout = reply_timeout
        self.scene_timeout = scene_timeout
        self.heartbeat_interval = heartbeat_interval
        self.reconnect_delay = reconnect_delay
        self._failures_before_unavailable = failures_before_unavailable

        self._writer: WriterLike | None = None
        self._queue: deque[_Pending] = deque()
        self._queue_event = asyncio.Event()
        self._inflight: _InFlight | None = None
        self._last_send = 0.0
        self._last_rx = 0.0
        self._failures = 0
        self._connected = False
        self._available = False
        self._closing = False
        self._main_task: asyncio.Task[None] | None = None
        self._first_connect = asyncio.Event()

        self._notification_listeners: list[NotificationListener] = []
        self._availability_listeners: list[AvailabilityListener] = []

    # ------------------------------------------------------------------ API

    @property
    def connected(self) -> bool:
        """Return True if the transport is open."""
        return self._connected

    @property
    def available(self) -> bool:
        """Return True if the DME is answering."""
        return self._available

    def add_notification_listener(self, listener: NotificationListener) -> Callable[[], None]:
        """Register a callback for every data line received from the DME."""
        self._notification_listeners.append(listener)
        return lambda: self._notification_listeners.remove(listener)

    def add_availability_listener(self, listener: AvailabilityListener) -> Callable[[], None]:
        """Register a callback for availability changes."""
        self._availability_listeners.append(listener)
        return lambda: self._availability_listeners.remove(listener)

    async def start(self, wait: float | None = None) -> None:
        """Start the connection loop; optionally wait for the first connect attempt."""
        self._closing = False
        if self._main_task is None:
            self._main_task = asyncio.create_task(self._run(), name="yamaha_dme_client")
        if wait:
            try:
                await asyncio.wait_for(self._first_connect.wait(), wait)
            except TimeoutError:
                pass

    async def stop(self) -> None:
        """Close the connection and stop reconnecting."""
        self._closing = True
        task, self._main_task = self._main_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._close_writer()
        self._fail_queue(DmeNotConnectedError("Client stopped"))
        self._set_available(False)

    async def send(
        self,
        command: Command,
        *,
        coalesce: bool = False,
        retries: int = 1,
        timeout: float | None = None,
    ) -> Notification | None:
        """Queue a command and return its data line (or None for one-line replies)."""
        if not self._connected:
            raise DmeNotConnectedError("Not connected to the DME")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Notification | None] = loop.create_future()
        if timeout is None:
            timeout = (
                self.scene_timeout if command.name in SLOW_COMMANDS else self.reply_timeout
            )
        pending = _Pending(command, [future], coalesce, retries, timeout)
        if coalesce:
            for queued in self._queue:
                if queued.coalesce and queued.coalesce_key == pending.coalesce_key:
                    queued.command = command
                    queued.futures.append(future)
                    return await future
        self._queue.append(pending)
        self._queue_event.set()
        return await future

    # ------------------------------------------------------------ internals

    def _set_available(self, available: bool) -> None:
        if available == self._available:
            return
        self._available = available
        _LOGGER.debug("DME available: %s", available)
        for listener in list(self._availability_listeners):
            try:
                listener(available)
            except Exception:
                _LOGGER.exception("Error in availability listener")

    async def _close_writer(self) -> None:
        writer, self._writer = self._writer, None
        self._connected = False
        if writer is None:
            return
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), 2)
        except Exception:  # noqa: BLE001 - best effort on a broken transport
            _LOGGER.debug("Error closing transport", exc_info=True)

    def _fail_queue(self, err: Exception) -> None:
        while self._queue:
            for future in self._queue.popleft().futures:
                if not future.done():
                    future.set_exception(err)

    async def _run(self) -> None:
        while not self._closing:
            try:
                reader, self._writer = await self._connect()
            except Exception as err:  # noqa: BLE001 - any transport failure
                _LOGGER.warning("Cannot open DME connection: %s", err)
                self._first_connect.set()
                self._set_available(False)
                await asyncio.sleep(self.reconnect_delay)
                continue

            _LOGGER.debug("DME transport open")
            self._connected = True
            self._failures = 0
            self._first_connect.set()
            tasks = [
                asyncio.create_task(self._read_loop(reader)),
                asyncio.create_task(self._write_loop()),
                asyncio.create_task(self._heartbeat_loop()),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if (exc := task.exception()) is not None:
                        _LOGGER.warning("DME connection lost: %s", exc)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await self._close_writer()
                self._fail_queue(DmeNotConnectedError("Connection lost"))
                self._inflight = None
                self._set_available(False)
            if not self._closing:
                await asyncio.sleep(self.reconnect_delay)

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        while True:
            raw = await reader.readline()
            if not raw:
                raise ConnectionError("Transport closed")
            self.handle_line(raw.decode("ascii", errors="replace"))

    def handle_line(self, text: str) -> None:
        """Process one received line (public for tests)."""
        try:
            parsed = parse_line(text)
        except DmeProtocolError as err:
            _LOGGER.debug("Ignoring malformed line: %s", err)
            return
        if parsed is None:
            if text.strip():
                _LOGGER.debug("Ignoring unknown line: %r", text)
            return

        self._last_rx = time.monotonic()
        self._failures = 0
        self._set_available(True)

        inflight = self._inflight
        if isinstance(parsed, Ack):
            if (
                inflight is not None
                and inflight.command.name == parsed.command
                and not inflight.ack.done()
            ):
                inflight.ack.set_result(parsed.ok)
            else:
                _LOGGER.debug("Unexpected ACK: %s", text.strip())
            return

        if (
            inflight is not None
            and inflight.command.reply_key == parsed.key
            and inflight.ack.done()
            and not inflight.data.done()
        ):
            inflight.data.set_result(parsed)

        for listener in list(self._notification_listeners):
            try:
                listener(parsed)
            except Exception:
                _LOGGER.exception("Error in notification listener")

    async def _write_loop(self) -> None:
        while True:
            if not self._queue:
                self._queue_event.clear()
                await self._queue_event.wait()
                continue
            pending = self._queue.popleft()
            try:
                result = await self._execute(pending)
            except DmeError as err:
                for future in pending.futures:
                    if not future.done():
                        future.set_exception(err)
                continue
            except BaseException:
                # Cancelled (connection lost) or a transport write error.
                for future in pending.futures:
                    if not future.done():
                        future.set_exception(DmeNotConnectedError("Connection lost"))
                raise
            for future in pending.futures:
                if not future.done():
                    future.set_result(result)

    async def _execute(self, pending: _Pending) -> Notification | None:
        attempts = pending.retries + 1
        for attempt in range(attempts):
            # Pace commands so the DME's receive buffer never backs up.
            wait = self._last_send + self.command_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            writer = self._writer
            if writer is None:
                raise DmeNotConnectedError("Not connected to the DME")

            command = pending.command
            inflight = _InFlight(command)
            self._inflight = inflight
            _LOGGER.debug("TX %s", command)
            writer.write(command.encode())
            await writer.drain()
            self._last_send = time.monotonic()
            try:
                async with asyncio.timeout(pending.timeout):
                    ok = await inflight.ack
                    self.response_time = time.monotonic() - self._last_send
                    if not ok:
                        raise DmeCommandError(f"DME rejected command: {command}")
                    if command.reply_key is None:
                        return None
                    return await inflight.data
            except TimeoutError:
                self.response_time = pending.timeout
                self._failures += 1
                _LOGGER.debug(
                    "No reply to %s (attempt %d/%d)", command, attempt + 1, attempts
                )
                if self._failures >= self._failures_before_unavailable:
                    self._set_available(False)
            finally:
                self._inflight = None
        raise DmeTimeoutError(f"No reply from DME to: {pending.command}")

    async def _heartbeat_loop(self) -> None:
        # Probe immediately so availability is known right after connecting.
        while True:
            idle = time.monotonic() - self._last_rx
            if idle >= self.heartbeat_interval or not self._available:
                try:
                    await self.send(get_current_scene(), retries=0)
                except DmeNotConnectedError:
                    return
                except DmeError:
                    pass
            await asyncio.sleep(
                self.heartbeat_interval if self._available else self.reconnect_delay
            )
