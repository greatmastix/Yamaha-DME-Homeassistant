"""Config flow: serial port, then the Remote Control Setup List as a table."""

from __future__ import annotations

import asyncio
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    ObjectSelector,
    ObjectSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    SerialPortSelector,
    TextSelector,
)

from . import make_client
from .const import CONF_PARAMETERS, CONF_PORT, DOMAIN
from .params import (
    CONTROL_AUTO,
    CONTROLS,
    FUNCTION_METER,
    FUNCTION_PARAMETER,
    ROW_CONTROL,
    ROW_FUNCTION,
    ROW_INDEX,
    ROW_LABELS,
    ROW_MAX,
    ROW_MIN,
    ROW_NAME,
    ROW_PARAMETER,
    ROW_SCALE,
    ROW_STEP,
    ROW_TYPE,
    ROW_UNIT,
    TYPE_CURVE,
    TYPE_DB,
    TYPE_NONE,
    RowError,
    resolve_rows,
)

CONNECT_TIMEOUT = 3


def _select(options: list[tuple[str, str]]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=v, label=label) for v, label in options],
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def _field(label: str, selector: Any, *, required: bool = False, default: Any = None) -> dict[str, Any]:
    field: dict[str, Any] = {"label": label, "selector": selector, "required": required}
    if default is not None:
        field["default"] = default
    return field


# Columns mirror DME Designer's Remote Control Setup List, plus optional overrides.
ROW_SELECTOR = ObjectSelector(
    ObjectSelectorConfig(
        multiple=True,
        label_field=ROW_PARAMETER,
        description_field=ROW_NAME,
        fields={
            ROW_INDEX: _field(
                "Index",
                NumberSelector(NumberSelectorConfig(min=1, max=256, step=1, mode=NumberSelectorMode.BOX)),
                required=True,
            ),
            ROW_FUNCTION: _field(
                "Function",
                _select([(FUNCTION_PARAMETER, "Parameter Value Edit"), (FUNCTION_METER, "Level Meter")]),
                required=True,
                default=FUNCTION_PARAMETER,
            ),
            ROW_PARAMETER: _field("Parameter", TextSelector(), required=True),
            ROW_MIN: _field("Min", TextSelector()),
            ROW_MAX: _field("Max", TextSelector()),
            ROW_TYPE: _field(
                "Type",
                _select([(TYPE_NONE, "--"), (TYPE_DB, "dB"), (TYPE_CURVE, "Curve Table")]),
                default=TYPE_NONE,
            ),
            ROW_NAME: _field("Name (optional)", TextSelector()),
            ROW_UNIT: _field("Unit (optional)", TextSelector()),
            ROW_SCALE: _field(
                "Scale: protocol value per unit (optional)",
                NumberSelector(NumberSelectorConfig(min=0.001, step="any", mode=NumberSelectorMode.BOX)),
            ),
            ROW_STEP: _field(
                "Step: slider increment, e.g. 1 or 3 (optional)",
                NumberSelector(NumberSelectorConfig(min=0.001, step="any", mode=NumberSelectorMode.BOX)),
            ),
            ROW_CONTROL: _field(
                "Entity type",
                _select([(c, c.replace("_", " ").capitalize()) for c in CONTROLS]),
                default=CONTROL_AUTO,
            ),
            ROW_LABELS: _field("Option labels, comma separated (select only)", TextSelector()),
        },
    )
)


def _parameters_schema(rows: list[dict[str, Any]]) -> probatio.Schema:
    return probatio.Schema({probatio.Optional(CONF_PARAMETERS, default=rows): ROW_SELECTOR})


def _validate(user_input: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str]]:
    """Return (rows, errors, placeholders)."""
    rows = [dict(row) for row in user_input.get(CONF_PARAMETERS, [])]
    try:
        resolve_rows(rows)
    except RowError as err:
        return rows, {"base": err.key}, {"row": str(err.row)}
    for row in rows:
        row[ROW_INDEX] = int(row[ROW_INDEX])
    return rows, {}, {}


async def _dme_answers(port: str) -> bool:
    """Open the port and wait for the DME to answer the GCS heartbeat."""
    client = make_client(port)
    await client.start()
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            while not client.available:
                await asyncio.sleep(0.1)
        return True
    except TimeoutError:
        return False
    finally:
        await client.stop()


class DmeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a Yamaha DME."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry) -> DmeOptionsFlow:
        """Edit the parameter table later."""
        return DmeOptionsFlow()

    @override
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the serial port."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_PORT])
            self._abort_if_unique_id_configured()
            if await _dme_answers(user_input[CONF_PORT]):
                self._data = user_input
                return await self.async_step_parameters()
            errors["base"] = "no_response"

        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME, default="Yamaha DME"): TextSelector(),
                probatio.Required(CONF_PORT): SerialPortSelector(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_parameters(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Enter the Remote Control Setup List."""
        rows: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            rows, errors, placeholders = _validate(user_input)
            if not errors:
                return self.async_create_entry(
                    title=self._data[CONF_NAME],
                    data={CONF_PORT: self._data[CONF_PORT]},
                    options={CONF_PARAMETERS: rows},
                )
        return self.async_show_form(
            step_id="parameters",
            data_schema=_parameters_schema(rows),
            errors=errors,
            description_placeholders=placeholders,
        )


class DmeOptionsFlow(OptionsFlowWithReload):
    """Edit the Remote Control Setup List; the entry reloads on save."""

    @override
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the table."""
        rows = list(self.config_entry.options.get(CONF_PARAMETERS, []))
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            rows, errors, placeholders = _validate(user_input)
            if not errors:
                return self.async_create_entry(data={CONF_PARAMETERS: rows})
        return self.async_show_form(
            step_id="init",
            data_schema=_parameters_schema(rows),
            errors=errors,
            description_placeholders=placeholders,
        )
