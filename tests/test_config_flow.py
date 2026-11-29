"""Tests for the config and options flow."""

from __future__ import annotations

from unittest.mock import patch

from custom_components.yamaha_dme.const import CONF_PARAMETERS, CONF_PORT, DOMAIN
from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from test_params import USER_ROWS

ANSWERS = "custom_components.yamaha_dme.config_flow._dme_answers"
USER_INPUT = {CONF_NAME: "Yamaha DME", CONF_PORT: "/dev/ttyUSB0"}
# The UI sends Min/Max as typed text.
UI_ROWS = [{k: str(v) if k in ("min", "max") else v for k, v in row.items()} for row in USER_ROWS]


async def test_full_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    with patch(ANSWERS, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["step_id"] == "parameters"

    # Duplicate index -> error, then fixed.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PARAMETERS: [UI_ROWS[0], UI_ROWS[0]]}
    )
    assert result["errors"] == {"base": "duplicate_index"}

    with patch("custom_components.yamaha_dme.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PARAMETERS: UI_ROWS})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_PORT: "/dev/ttyUSB0"}
    assert result["options"][CONF_PARAMETERS][0]["index"] == 1


async def test_no_response(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    with patch(ANSWERS, return_value=False):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "no_response"}
