"""The Yamaha DME integration (RS-232C remote control protocol)."""

from __future__ import annotations

from serialx import Parity, StopBits, open_serial_connection

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .client import DmeClient
from .const import CONF_PARAMETERS, CONF_PORT
from .hub import DmeHub
from .params import resolve_rows
from .protocol import BAUDRATE

type DmeConfigEntry = ConfigEntry[DmeHub]


def make_client(port: str) -> DmeClient:
    """Create a client for a serial port (or a ``socket://host:port`` bridge)."""

    # Fixed by the DME: 38400 baud, 8N1, no flow control.
    settings = {"baudrate": BAUDRATE, "byte_size": 8, "parity": Parity.NONE, "stopbits": StopBits.ONE}
    if "://" not in port:
        settings["exclusive"] = True  # keep other software off a local serial port

    async def connect():
        return await open_serial_connection(url=port, **settings)

    return DmeClient(connect)


async def async_setup_entry(hass: HomeAssistant, entry: DmeConfigEntry) -> bool:
    """Set up a DME from a config entry."""
    specs = resolve_rows(entry.options.get(CONF_PARAMETERS, []))
    hub = DmeHub(hass, make_client(entry.data[CONF_PORT]), specs)
    entry.runtime_data = hub

    platforms = {Platform(spec.control) for spec in specs}
    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    await hub.async_start()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DmeConfigEntry) -> bool:
    """Unload a config entry."""
    hub = entry.runtime_data
    platforms = {Platform(spec.control) for spec in hub.specs}
    unloaded = await hass.config_entries.async_unload_platforms(entry, platforms)
    if unloaded:
        await hub.async_stop()
    return unloaded
