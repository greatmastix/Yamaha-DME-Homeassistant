"""End-to-end tests: config entry -> entities -> simulated DME."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.yamaha_dme.const import CONF_PARAMETERS, CONF_PORT, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from test_params import USER_ROWS


async def wait_for_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    async with asyncio.timeout(3):
        while (state := hass.states.get(entity_id)) is None or state.state != expected:
            await asyncio.sleep(0.02)


async def setup_entry(hass: HomeAssistant, rows: list[dict] = USER_ROWS) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Yamaha DME",
        data={CONF_PORT: "/dev/ttyUSB0"},
        options={CONF_PARAMETERS: rows},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities_follow_dme(hass: HomeAssistant, mock_serial) -> None:
    dme = mock_serial
    entry = await setup_entry(hass)

    await wait_for_state(hass, "number.yamaha_dme_main_level", "-20")
    await wait_for_state(hass, "number.yamaha_dme_speaker_processor_lpf_frequency", "2000")
    await wait_for_state(hass, "number.yamaha_dme_audio_detector_threshold", "-40")
    await wait_for_state(hass, "binary_sensor.yamaha_dme_audio_detector", "off")

    # HA -> DME
    await hass.services.async_call(
        "number", "set_value",
        {"entity_id": "number.yamaha_dme_main_level", "value": -6.5},
        blocking=True,
    )
    assert dme.params[1] == -650

    # DME -> HA (front panel change, audio detector trigger)
    dme.send("PRM 0 2 -1000")
    await wait_for_state(hass, "number.yamaha_dme_sub_level", "-10")
    dme.send("MTR 0 4 CUR 1 HOLD 1")
    await wait_for_state(hass, "binary_sensor.yamaha_dme_audio_detector", "on")

    # Scene recall on the DME triggers a full re-read.
    dme.params[3] = 400
    dme.send("SCN 0 2")
    await wait_for_state(hass, "number.yamaha_dme_speaker_processor_lpf_frequency", "400")

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert "QCMT 0 4 0" in dme.received


async def test_ui_refreshes_when_dme_keeps_its_value(hass: HomeAssistant, mock_serial) -> None:
    dme = mock_serial
    entry = await setup_entry(hass)
    entity_id = "number.yamaha_dme_audio_detector_threshold"
    await wait_for_state(hass, entity_id, "-40")
    before = hass.states.get(entity_id).last_reported

    # The DME clamps or ignores the request and echoes its unchanged value.
    dme._cmd_spr = lambda args: ["SPR OK", f"PRM 0 {args[1]} {dme.params[int(args[1])]}"]
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": -10}, blocking=True
    )
    state = hass.states.get(entity_id)
    assert (state.state, state.last_reported > before) == ("-40", True)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_media_player_volume(hass: HomeAssistant, mock_serial) -> None:
    dme = mock_serial
    row = {**USER_ROWS[0], "min": -40, "max": 10, "step": 5, "control": "media_player"}
    entry = await setup_entry(hass, [row])
    entity_id = "media_player.yamaha_dme_main_level"
    await wait_for_state(hass, entity_id, "on")
    assert hass.states.get(entity_id).attributes["volume_level"] == 0.4  # -20 dB

    await hass.services.async_call(
        "media_player", "volume_set", {"entity_id": entity_id, "volume_level": 0.5}, blocking=True
    )
    assert dme.params[1] == -1500
    await hass.services.async_call("media_player", "volume_up", {"entity_id": entity_id}, blocking=True)
    assert dme.params[1] == -1000
    await hass.config_entries.async_unload(entry.entry_id)


async def test_eq_card_is_served(hass: HomeAssistant, mock_serial, auto_enable_custom_integrations) -> None:
    entry = await setup_entry(hass)
    [[served]] = hass.http.async_register_static_paths.await_args.args
    assert Path(served.path).is_file()
    _, url = auto_enable_custom_integrations.call_args.args
    assert url.startswith(f"{served.url_path}?v=")
    await hass.config_entries.async_unload(entry.entry_id)


async def test_unavailable_when_dme_silent(hass: HomeAssistant, mock_serial) -> None:
    dme = mock_serial
    entry = await setup_entry(hass)
    await wait_for_state(hass, "number.yamaha_dme_main_level", "-20")

    dme.disconnect()
    await wait_for_state(hass, "number.yamaha_dme_main_level", "unavailable")
    await hass.config_entries.async_unload(entry.entry_id)
