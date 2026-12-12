"""Read the Remote Control Setup List from a DME Designer project file (.daf).

A .daf file is XML, XORed with a fixed 64-byte key that starts at a different
position each time DME Designer saves. The setup list is stored in
``ExternalControlMap``; components are referenced by GUID, elements and
parameters only by number.

This module has no Home Assistant dependency.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import cycle
from typing import Any
from xml.etree import ElementTree

from .params import (
    FUNCTION_METER,
    FUNCTION_PARAMETER,
    ROW_FUNCTION,
    ROW_INDEX,
    ROW_MAX,
    ROW_MIN,
    ROW_PARAMETER,
    ROW_TYPE,
    TYPE_CURVE,
    TYPE_DB,
    TYPE_NONE,
)
from .protocol import NEG_INF_RAW

_KEY = bytes.fromhex(
    "0c0d0e0f102030405060708090a0b0c0665533cc5665002211aabb8899123456"
    "7889abcdef00112233445566778899aabbccddeeff0102030405060708090a0b"
)
_START = b"<!DOCTYPE DME>"
_FUNCTIONS = {"1": FUNCTION_PARAMETER, "2": FUNCTION_METER}

# (component type, element number, parameter number) -> names in DME Designer.
# The project file has no names; add entries here as they become known.
_PARAMETER_NAMES = {
    ("AudioDetector", 0, 0): ("Detect", "Threshold"),
    ("Fader", 0, 0): ("Fader", "Level"),
    ("SpeakerProcessor", 2, 2): ("Band", "LPFFrequency"),
    ("SpeakerProcessor", 4, 0): ("PEQ", "Q"),
    ("SpeakerProcessor", 4, 1): ("PEQ", "Frequency"),
    ("SpeakerProcessor", 4, 2): ("PEQ", "Gain"),
}

type Row = dict[str, Any]


class ProjectError(ValueError):
    """The project can't be imported. ``key`` is a translation key."""

    def __init__(self, key: str) -> None:
        """Initialize."""
        super().__init__(key)
        self.key = key


def scramble(data: bytes, start: int) -> bytes:
    """Scramble or unscramble a project file (XOR is its own inverse)."""
    return bytes(a ^ b for a, b in zip(data, cycle(_KEY[start:] + _KEY[:start])))


def _unscramble(data: bytes) -> bytes:
    for start in range(len(_KEY)):
        if scramble(data[: len(_START)], start) == _START:
            return scramble(data, start)
    raise ProjectError("invalid_project")


def read_project(data: bytes) -> list[tuple[str, list[Row]]]:
    """Return (device label, setup list rows) for each DME that has a setup list."""
    xml = _unscramble(data)
    if b"<Password></Password>" not in xml:
        raise ProjectError("protected_project")
    try:
        # Only <Main> is needed; the rest is the drawing, plus a binary trailer.
        text = xml[xml.index(b"<Main>") : xml.index(b"</Main>") + len(b"</Main>")]
        root = ElementTree.fromstring(text.decode("utf-8", errors="replace"))
        devices = list(_devices(root))
    except (ValueError, KeyError, TypeError, ElementTree.ParseError) as err:
        raise ProjectError("invalid_project") from err
    if not devices:
        raise ProjectError("empty_project")
    return devices


def merge_rows(imported: Iterable[Row], existing: Iterable[Mapping[str, Any]]) -> list[Row]:
    """Keep the user's own settings (range, name, step, ...) for parameters already set up."""
    known = {(row.get(ROW_FUNCTION), row.get(ROW_PARAMETER)): row for row in existing}
    return [
        {
            **row,
            **known.get((row[ROW_FUNCTION], row[ROW_PARAMETER]), {}),
            ROW_INDEX: row[ROW_INDEX],
            ROW_TYPE: row[ROW_TYPE],
        }
        for row in imported
    ]


def _devices(root: ElementTree.Element) -> Iterable[tuple[str, list[Row]]]:
    names = {dsp.findtext("GUID"): dsp.findtext("Name") for dsp in root.iter("DSP")}
    for zone in root.iter("ZoneConfig"):
        for device in zone.iter("DSPConfig"):
            components = {cpt.findtext("GUID"): cpt for cpt in device.iter("Cpt")}
            rows = [
                _row(control, components[control.findtext("PrmID/CptGUID")])
                for control in device.iter("ExternalControl")
                if control.findtext("Func") in _FUNCTIONS
            ]
            if rows:
                yield f"{names[device.findtext('DSPGUID')]} ({zone.findtext('Name')})", rows


def _row(control: ElementTree.Element, component: ElementTree.Element) -> Row:
    row = {
        ROW_INDEX: int(control.findtext("Index")) + 1,
        ROW_FUNCTION: _FUNCTIONS[control.findtext("Func")],
        ROW_PARAMETER: f"Component:{component.findtext('Name')}",
        ROW_TYPE: TYPE_NONE,
    }
    if row[ROW_FUNCTION] == FUNCTION_METER:
        return row

    element, x, y, number = (int(control.findtext(f"PrmID/{tag}")) for tag in ("ElmNo", "X", "Y", "PrmNo"))
    group, name = _PARAMETER_NAMES.get(
        (component.findtext("DBSpec/DatabaseName"), element, number),
        (f"Element {element}", f"Element {element} Parameter {number}"),
    )
    row[ROW_PARAMETER] += f":{group}:{x + 1}:{y + 1}:{name}"
    row[ROW_MIN] = _tidy(control.findtext("Min/Val"))
    row[ROW_MAX] = _tidy(control.findtext("Max/Val"))
    if control.findtext("Type") == "1":
        row[ROW_TYPE] = TYPE_CURVE
    elif row[ROW_MIN] == str(NEG_INF_RAW):
        row[ROW_TYPE] = TYPE_DB
    return row


def _tidy(number: str) -> str:
    """Shorten "20.000000" to "20"."""
    return number.rstrip("0").rstrip(".") if "." in number else number
