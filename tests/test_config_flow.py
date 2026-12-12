"""Tests for the config and options flow."""

from __future__ import annotations

from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.yamaha_dme.const import CONF_PARAMETERS, CONF_PORT, DOMAIN
from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from test_params import USER_ROWS
from test_project import make_project

ANSWERS = "custom_components.yamaha_dme.config_flow._dme_answers"
USER_INPUT = {CONF_NAME: "Yamaha DME", CONF_PORT: "/dev/ttyUSB0"}
# The UI sends Min/Max as typed text.
UI_ROWS = [{k: str(v) if k in ("min", "max") else v for k, v in row.items()} for row in USER_ROWS]


async def test_full_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    with patch(ANSWERS, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["step_id"] == "import"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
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


@pytest.fixture
def upload(tmp_path):
    """Make process_uploaded_file return the given project."""
    path = tmp_path / "project.daf"
    with patch(
        "custom_components.yamaha_dme.config_flow.process_uploaded_file",
        side_effect=lambda hass, file_id: nullcontext(path),
    ):
        yield path.write_bytes


async def test_import_project(hass: HomeAssistant, upload) -> None:
    """Re-import via the options: errors, device choice, merge, save."""
    sub = {**UI_ROWS[1], "max": "100", "control": "media_player"}
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_PORT: "/dev/ttyUSB0"}, options={CONF_PARAMETERS: [sub]})
    entry.add_to_hass(hass)
    flow = hass.config_entries.options
    result = await flow.async_init(entry.entry_id)
    assert result["step_id"] == "import"

    upload(b"not a project")
    result = await flow.async_configure(result["flow_id"], {"project_file": str(uuid4())})
    assert result["errors"] == {"base": "invalid_project"}

    upload(make_project(devices=("A", "B")))
    result = await flow.async_configure(result["flow_id"], {"project_file": str(uuid4())})
    assert result["step_id"] == "device"
    result = await flow.async_configure(result["flow_id"], {"device": "1"})
    assert result["step_id"] == "parameters"

    # The table is prefilled; submitting it unchanged saves it.
    rows = result["data_schema"]({})[CONF_PARAMETERS]
    assert len(rows) == 8
    result = await flow.async_configure(result["flow_id"], {CONF_PARAMETERS: rows})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PARAMETERS][1] == sub
