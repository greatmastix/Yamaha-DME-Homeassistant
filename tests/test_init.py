"""End-to-end tests: config entry -> entities -> simulated DME."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.yamaha_dme.const import CONF_PARAMETERS, CONF_PORT, DOMAIN
from custom_components.yamaha_dme.websocket import subscribe_meter
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from fake_dme import FakeDme
from test_params import USER_ROWS


async def wait_for_state(hass: HomeAssistant, entity_id: str, expected: str) -> None:
    async with asyncio.timeout(3):
        while (state := hass.states.get(entity_id)) is None or state.state != expected:
            await asyncio.sleep(0.02)


async def wait_for_command(dme: FakeDme, command: str, count: int = 1) -> None:
    async with asyncio.timeout(3):
        while dme.received.count(command) < count:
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


async def test_cards_are_served(hass: HomeAssistant, mock_serial, auto_enable_custom_integrations) -> None:
    entry = await setup_entry(hass)
    [served] = hass.http.async_register_static_paths.await_args.args
    loaded = [call.args[1] for call in auto_enable_custom_integrations.call_args_list]
    assert len(served) == len(loaded) == 2
    for path, url in zip(served, loaded):
        assert Path(path.path).is_file()
        assert url.startswith(f"{path.url_path}?v=")
    await hass.config_entries.async_unload(entry.entry_id)


async def test_meter_stream(hass: HomeAssistant, mock_serial) -> None:
    """An open meter card gets fast levels; the sensor keeps its normal rate."""
    dme = mock_serial
    dme.meters[6] = [-2000, -3000]
    row = {"index": 6, "function": "level_meter", "parameter": "Component:Sub Pre"}
    entry = await setup_entry(hass, [row])
    entity_id = "sensor.yamaha_dme_sub_pre"
    await wait_for_state(hass, entity_id, "-20")
    assert dme.received.count("SMC 0 500") == 2  # before and after reading all values

    connection = Mock(subscriptions={})
    subscribe_meter(hass, connection, {"id": 1, "entity_id": entity_id, "interval": 100})
    connection.send_result.assert_called_once_with(1)
    await wait_for_command(dme, "SMC 0 100")

    connection.send_message.reset_mock()
    for level in (-1000, -900, -800):
        dme.send(f"MTR 0 6 CUR {level} -3000 HOLD -700 -3000")
    async with asyncio.timeout(3):
        while connection.send_message.call_count < 3:
            await asyncio.sleep(0.02)
    event = connection.send_message.call_args.args[0]["event"]
    assert event == {"current": (-800, -3000), "hold": (-700, -3000)}
    assert hass.states.get(entity_id).state != "-8"  # only the first of the burst, if any

    connection.subscriptions[1]()
    await wait_for_command(dme, "SMC 0 500", count=3)
    assert await hass.config_entries.async_unload(entry.entry_id)

    # Unknown entities and unloaded devices are refused.
    subscribe_meter(hass, connection, {"id": 2, "entity_id": entity_id, "interval": 100})
    connection.send_error.assert_called_once()
    assert 2 not in connection.subscriptions


async def test_meters_keep_running_when_card_closes(hass: HomeAssistant, mock_serial) -> None:
    """Closing a card while the DME answers late must not leave the meters stopped."""
    dme = mock_serial
    entry = await setup_entry(hass, [{"index": 4, "function": "level_meter", "parameter": "Component:Main"}])
    await wait_for_command(dme, "GCMT 0 4 0")
    hub = entry.runtime_data
    unsubscribe = hub.subscribe_meter(4, 100, Mock())

    def close_card(args: list[str]) -> list[str]:
        if hub._meter_cycle == 100:
            unsubscribe()
        return ["GCS OK", "CSN 0 0"]

    dme._cmd_gcs = close_card
    with patch("custom_components.yamaha_dme.hub.MAX_RESPONSE_TIME", -1):  # every answer is late
        await wait_for_command(dme, "SMC 0 100")
        await wait_for_command(dme, "SMC 0 500", count=3)
        await asyncio.sleep(0.5)
        meter_commands = [c for c in dme.received if c.startswith(("GCMT", "QCMT"))]
        assert meter_commands[-1] == "GCMT 0 4 0"

        # Opening the card again is fast again.
        hub.subscribe_meter(4, 100, Mock())
        await wait_for_command(dme, "SMC 0 100", count=2)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_unavailable_when_dme_silent(hass: HomeAssistant, mock_serial) -> None:
    dme = mock_serial
    entry = await setup_entry(hass)
    await wait_for_state(hass, "number.yamaha_dme_main_level", "-20")

    dme.disconnect()
    await wait_for_state(hass, "number.yamaha_dme_main_level", "unavailable")
    await hass.config_entries.async_unload(entry.entry_id)
