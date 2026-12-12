"""Interpretation of Remote Control Setup List rows.

Each row the user enters mirrors one row of DME Designer's *Remote Control
Setup List*: index, function, parameter path, min, max and type. From that
we derive the Home Assistant entity type, unit and value scaling. Optional
columns (name, unit, scale, step, control, labels) override the guesses.

This module has no Home Assistant dependency.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
import re
from typing import Any

from .protocol import (
    CURVE_MAX_POSITION,
    MAX_INDEX,
    MIN_INDEX,
    NEG_INF_RAW,
    curve_position_to_db,
    db_to_curve_position,
)

# Row keys (also used as config entry option keys).
ROW_INDEX = "index"
ROW_FUNCTION = "function"
ROW_PARAMETER = "parameter"
ROW_MIN = "min"
ROW_MAX = "max"
ROW_TYPE = "type"
ROW_NAME = "name"
ROW_UNIT = "unit"
ROW_SCALE = "scale"
ROW_STEP = "step"
ROW_CONTROL = "control"
ROW_LABELS = "labels"

FUNCTION_PARAMETER = "parameter_value_edit"
FUNCTION_METER = "level_meter"
FUNCTIONS = (FUNCTION_PARAMETER, FUNCTION_METER)

TYPE_DB = "db"
TYPE_CURVE = "curve_table"
TYPE_NONE = "none"
TYPES = (TYPE_NONE, TYPE_DB, TYPE_CURVE)

CONTROL_AUTO = "auto"
CONTROL_NUMBER = "number"
CONTROL_SWITCH = "switch"
CONTROL_SELECT = "select"
CONTROL_MEDIA_PLAYER = "media_player"
CONTROL_SENSOR = "sensor"
CONTROL_BINARY_SENSOR = "binary_sensor"
CONTROLS = (
    CONTROL_AUTO,
    CONTROL_NUMBER,
    CONTROL_SWITCH,
    CONTROL_SELECT,
    CONTROL_MEDIA_PLAYER,
    CONTROL_SENSOR,
    CONTROL_BINARY_SENSOR,
)

UNIT_DB = "dB"
UNIT_HZ = "Hz"

# Display value used for -Inf (matches the dB method's -13801 raw value).
NEG_INF_DB = NEG_INF_RAW / 100

_SWITCH_NAMES = {"on", "mute", "bypass", "polarity", "phase", "invert", "enable", "solo"}
_SELECT_NAMES = {"position", "select", "source", "input"}
_DB_HINTS = ("level", "gain", "threshold", "thresh", "makeup", "trim", "volume", "db")
_HZ_HINTS = ("frequency", "freq", "hz")


class RowError(ValueError):
    """A row is invalid. ``key`` is a translation key, ``row`` is 1-based."""

    def __init__(self, key: str, row: int, detail: str = "") -> None:
        """Initialize."""
        super().__init__(f"Row {row}: {key} {detail}".strip())
        self.key = key
        self.row = row
        self.detail = detail


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    """A fully resolved row."""

    index: int
    function: str
    parameter: str
    name: str
    type: str
    control: str
    unit: str | None
    scale: float
    min: float | None
    max: float | None
    labels: tuple[str, ...] = ()
    step_size: float | None = None

    # ----------------------------------------------------------- helpers

    @property
    def is_meter(self) -> bool:
        """Return True for Level Meter rows."""
        return self.function == FUNCTION_METER

    @property
    def curve(self) -> bool:
        """Return True if the row uses the curve table method (SVL/GVL/VOL)."""
        return self.type == TYPE_CURVE

    @property
    def curve_max_db(self) -> float:
        """Return the maximum of a curve table fader (0 or 10 dB)."""
        return 10.0 if (self.max or 0) > 5 else 0.0

    @property
    def step(self) -> float:
        """Return the step set by the user, or a sensible default."""
        if self.step_size:
            return self.step_size
        if self.curve:
            return 0.05
        if self.unit == UNIT_DB:
            return 0.1 if self.scale >= 10 else 1.0
        if self.scale > 1:
            return 1 / self.scale
        return 1.0

    def raw_to_native(self, raw: int) -> float:
        """Convert a protocol value to the value shown in Home Assistant."""
        if self.curve:
            return curve_position_to_db(raw, self.curve_max_db)
        if self.unit == UNIT_DB and raw <= NEG_INF_RAW and self.scale == 100:
            return NEG_INF_DB
        value = raw / self.scale
        return int(value) if float(value).is_integer() else value

    def native_to_raw(self, value: float) -> int:
        """Convert a Home Assistant value to the protocol value."""
        if self.curve:
            return db_to_curve_position(value, self.curve_max_db)
        if self.step_size:
            value = round(value / self.step_size) * self.step_size
        if self.min is not None:
            value = max(self.min, value)
        if self.max is not None:
            value = min(self.max, value)
        return round(value * self.scale)

    def option_for_raw(self, raw: int) -> str | None:
        """Return the select option for a raw value."""
        base = int(self.min or 0)
        pos = raw - base
        if self.labels and 0 <= pos < len(self.labels):
            return self.labels[pos]
        return str(raw)

    def options(self) -> list[str]:
        """Return the select options."""
        low, high = int(self.min or 0), int(self.max or 0)
        return [self.option_for_raw(v) or str(v) for v in range(low, high + 1)]

    def raw_for_option(self, option: str) -> int:
        """Return the raw value for a select option."""
        if self.labels and option in self.labels:
            return int(self.min or 0) + self.labels.index(option)
        return int(option)


# ---------------------------------------------------------------------------


def split_path(parameter: str) -> list[str]:
    """Split ``Component:Main:Fader:1:1:Level`` into its parts (without 'Component')."""
    parts = [p.strip() for p in parameter.split(":") if p.strip()]
    if parts and parts[0].lower() == "component":
        parts = parts[1:]
    return parts


def _split_camel(text: str) -> str:
    # "LPFFrequency" -> "LPF Frequency", "HighShelfGain" -> "High Shelf Gain"
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)


def default_name(parameter: str) -> str:
    """Derive a friendly name from a DME Designer parameter path."""
    parts = split_path(parameter)
    if not parts:
        return parameter.strip() or "Parameter"
    if len(parts) == 1:
        return parts[0]
    component, leaf = parts[0], parts[-1]
    numbers = [p for p in parts[1:-1] if p.isdigit() and p != "1"]
    name = f"{component} {_split_camel(leaf)}"
    if numbers:
        name += " " + " ".join(numbers)
    return name


def _leaf(parameter: str) -> str:
    parts = split_path(parameter)
    return parts[-1].lower() if parts else ""


def guess_unit(parameter: str, type_: str) -> str | None:
    """Guess the unit from the type and parameter name."""
    if type_ in (TYPE_DB, TYPE_CURVE):
        return UNIT_DB
    leaf = _leaf(parameter)
    if any(h in leaf for h in _HZ_HINTS):
        return UNIT_HZ
    if any(h in leaf for h in _DB_HINTS):
        return UNIT_DB
    return None


def guess_control(parameter: str, function: str, minimum: float | None, maximum: float | None, unit: str | None) -> str:
    """Pick the entity platform for a row."""
    if function == FUNCTION_METER:
        if "audio detector" in parameter.lower():
            return CONTROL_BINARY_SENSOR
        return CONTROL_SENSOR
    leaf = _leaf(parameter)
    if leaf in _SWITCH_NAMES or (minimum == 0 and maximum == 1 and unit is None):
        return CONTROL_SWITCH
    if leaf in _SELECT_NAMES and minimum is not None and maximum is not None:
        return CONTROL_SELECT
    return CONTROL_NUMBER


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip().lower().replace("db", "").replace("hz", "").strip()
        if text in ("", "---", "--", "-"):
            return None
        if text in ("-inf", "-infinity", "-infinityd", "-infinitydb"):
            return NEG_INF_DB
        value = text
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(result) else result


def resolve_row(row: Mapping[str, Any], position: int = 1) -> ParameterSpec:
    """Validate a row and resolve all derived fields. Raises RowError."""
    try:
        index = int(row.get(ROW_INDEX))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise RowError("invalid_index", position) from None
    if not MIN_INDEX <= index <= MAX_INDEX:
        raise RowError("invalid_index", position)

    function = row.get(ROW_FUNCTION) or FUNCTION_PARAMETER
    if function not in FUNCTIONS:
        raise RowError("invalid_function", position)
    parameter = str(row.get(ROW_PARAMETER) or "").strip()
    type_ = row.get(ROW_TYPE) or TYPE_NONE
    if type_ not in TYPES:
        raise RowError("invalid_type", position)
    if function == FUNCTION_METER:
        type_ = TYPE_NONE

    minimum = _to_float(row.get(ROW_MIN))
    maximum = _to_float(row.get(ROW_MAX))
    unit = (str(row.get(ROW_UNIT) or "").strip() or None) if function == FUNCTION_PARAMETER else UNIT_DB
    if unit is None and function == FUNCTION_PARAMETER:
        unit = guess_unit(parameter, type_)

    raw_db = any(v is not None and abs(v) > 200 for v in (minimum, maximum))
    scale = _to_float(row.get(ROW_SCALE))
    if scale is None:
        # "dB" rows use dB x 100 (-13801..1000), and so do some "--" rows such as
        # an EQ gain (-1800..1800). Others use plain units (threshold: -90..0).
        scale = 100.0 if type_ == TYPE_DB or (unit == UNIT_DB and raw_db) else 1.0
    if scale <= 0:
        raise RowError("invalid_scale", position)
    step = _to_float(row.get(ROW_STEP))
    if step is not None and step <= 0:
        raise RowError("invalid_step", position)

    # DME Designer shows dB method faders as raw values (-13801 .. 1000) and
    # other parameters in display units (-90 .. 0). Normalise to display units.
    if unit == UNIT_DB and scale == 100 and raw_db:
        minimum = None if minimum is None else minimum / 100
        maximum = None if maximum is None else maximum / 100

    if type_ == TYPE_CURVE:
        if maximum is None:
            maximum = 10.0
        minimum = NEG_INF_DB
        maximum = 10.0 if maximum > 5 else 0.0

    if minimum is not None and maximum is not None and minimum >= maximum:
        raise RowError("min_not_below_max", position)

    control = row.get(ROW_CONTROL) or CONTROL_AUTO
    if control not in CONTROLS:
        raise RowError("invalid_control", position)
    if control == CONTROL_AUTO:
        control = guess_control(parameter, function, minimum, maximum, unit)
    if function == FUNCTION_METER and control not in (CONTROL_SENSOR, CONTROL_BINARY_SENSOR):
        raise RowError("meter_control", position)
    if function == FUNCTION_PARAMETER and control in (CONTROL_SENSOR, CONTROL_BINARY_SENSOR):
        raise RowError("invalid_control", position)
    if control in (CONTROL_NUMBER, CONTROL_MEDIA_PLAYER) and (minimum is None or maximum is None):
        raise RowError("min_max_required", position)
    if control == CONTROL_SELECT:
        if minimum is None or maximum is None or not float(minimum).is_integer() or not float(maximum).is_integer():
            raise RowError("select_needs_integers", position)
        if maximum - minimum > 255:
            raise RowError("select_too_many", position)

    labels_raw = row.get(ROW_LABELS) or ""
    labels = tuple(label.strip() for label in str(labels_raw).split(",") if label.strip())
    if len(set(labels)) != len(labels):
        raise RowError("duplicate_labels", position)

    name = str(row.get(ROW_NAME) or "").strip() or default_name(parameter) or f"Index {index}"

    return ParameterSpec(
        index=index,
        function=function,
        parameter=parameter,
        name=name,
        type=type_,
        control=control,
        unit=unit,
        scale=scale,
        min=minimum,
        max=maximum,
        labels=labels,
        step_size=step,
    )


def resolve_rows(rows: Iterable[Mapping[str, Any]]) -> list[ParameterSpec]:
    """Resolve all rows and check that indices are unique."""
    specs: list[ParameterSpec] = []
    seen: set[int] = set()
    for position, row in enumerate(rows, start=1):
        spec = resolve_row(row, position)
        if spec.index in seen:
            raise RowError("duplicate_index", position, str(spec.index))
        seen.add(spec.index)
        specs.append(spec)
    return sorted(specs, key=lambda s: s.index)


__all__ = [
    "CURVE_MAX_POSITION",
    "ParameterSpec",
    "RowError",
    "default_name",
    "resolve_row",
    "resolve_rows",
]
