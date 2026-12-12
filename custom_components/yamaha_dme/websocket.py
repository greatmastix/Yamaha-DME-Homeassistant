"""Websocket command that streams meter levels to the meter card.

Levels change many times per second. Sending them straight to open cards keeps
them out of the state machine and the history database.
"""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, METER_CYCLE_MS
from .hub import DmeHub
from .protocol import Notification


def _find_meter(hass: HomeAssistant, entity_id: str) -> tuple[DmeHub, int] | None:
    """Return the hub and setup list index of a meter entity."""
    entity = er.async_get(hass).async_get(entity_id)
    if entity is None or entity.platform != DOMAIN:
        return None
    entry = hass.config_entries.async_get_entry(entity.config_entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        return None
    hub: DmeHub = entry.runtime_data
    index = int(entity.unique_id.rpartition("_")[2])
    return (hub, index) if any(s.index == index and s.is_meter for s in hub.specs) else None


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/subscribe_meter",
        probatio.Required("entity_id"): str,
        probatio.Optional("interval", default=100): probatio.All(
            int, probatio.Range(min=50, max=METER_CYCLE_MS)
        ),
    }
)
@callback
def subscribe_meter(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the levels of all channels, in 1/100 dB, whenever the DME reports them."""
    if (meter := _find_meter(hass, msg["entity_id"])) is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Meter not found")
        return

    @callback
    def send(note: Notification) -> None:
        event = {"current": note.current, "hold": note.hold}
        connection.send_message(websocket_api.event_message(msg["id"], event))

    hub, index = meter
    connection.subscriptions[msg["id"]] = hub.subscribe_meter(index, msg["interval"], send)
    connection.send_result(msg["id"])
