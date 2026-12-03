"""Tests for interpreting Remote Control Setup List rows."""

from __future__ import annotations

import unittest

from dme_lib import params as m

# The user's DME24N setup list.
USER_ROWS = [
    {"index": 1, "function": "parameter_value_edit", "parameter": "Component:Main:Fader:1:1:Level", "min": -13801, "max": 1000, "type": "db"},
    {"index": 2, "function": "parameter_value_edit", "parameter": "Component:Sub:Fader:1:1:Level", "min": -13801, "max": 1000, "type": "db"},
    {"index": 3, "function": "parameter_value_edit", "parameter": "Component:Speaker Processor:Band:1:1:LPFFrequency", "min": 20.0, "max": 20000.0, "type": "none"},
    {"index": 4, "function": "level_meter", "parameter": "Component:Audio Detector"},
    {"index": 5, "function": "parameter_value_edit", "parameter": "Component:Audio Detector:Detect:1:1:Threshold", "min": -90, "max": 0, "type": "none"},
]


class UserListTests(unittest.TestCase):
    """The rows from the user's screenshot resolve sensibly."""

    def setUp(self) -> None:
        self.specs = {s.index: s for s in m.resolve_rows(USER_ROWS)}

    def test_faders(self) -> None:
        main = self.specs[1]
        self.assertEqual(main.name, "Main Level")
        self.assertEqual(main.control, "number")
        self.assertEqual((main.unit, main.scale, main.min, main.max), ("dB", 100, -138.01, 10.0))
        self.assertEqual(main.raw_to_native(-2000), -20)
        self.assertEqual(main.raw_to_native(-13801), -138.01)
        self.assertEqual(main.native_to_raw(-6.5), -650)
        self.assertEqual(main.native_to_raw(50), 1000)  # clamped

    def test_frequency(self) -> None:
        lpf = self.specs[3]
        self.assertEqual(lpf.name, "Speaker Processor LPF Frequency")
        self.assertEqual((lpf.control, lpf.unit, lpf.scale), ("number", "Hz", 1.0))
        self.assertEqual(lpf.raw_to_native(2000), 2000)
        self.assertEqual(lpf.native_to_raw(400), 400)

    def test_audio_detector(self) -> None:
        det = self.specs[4]
        self.assertTrue(det.is_meter)
        self.assertEqual((det.name, det.control), ("Audio Detector", "binary_sensor"))
        thr = self.specs[5]
        self.assertEqual((thr.name, thr.unit, thr.min, thr.max), ("Audio Detector Threshold", "dB", -90, 0))
        self.assertEqual((thr.scale, thr.native_to_raw(-40)), (1.0, -40))


class RowTests(unittest.TestCase):
    """Validation and inference."""

    def test_switch_and_select(self) -> None:
        on = m.resolve_row({"index": 1, "parameter": "Component:Fader:Fader:1:1:On", "min": "OFF", "max": "ON"})
        self.assertEqual(on.control, "switch")
        sel = m.resolve_row(
            {"index": 2, "parameter": "Component:Source Selector:Position:1:1:Position", "min": 1, "max": 4, "labels": "Mic, Line, Aux, BGM"}
        )
        self.assertEqual(sel.control, "select")
        self.assertEqual(sel.options(), ["Mic", "Line", "Aux", "BGM"])
        self.assertEqual(sel.raw_for_option("Aux"), 3)
        self.assertEqual(sel.option_for_raw(4), "BGM")

    def test_curve(self) -> None:
        spec = m.resolve_row({"index": 3, "parameter": "Component:Fader:Fader:1:1:Level", "min": "-INFINITYdB", "max": "10.00dB", "type": "curve_table"})
        self.assertTrue(spec.curve)
        self.assertEqual(spec.curve_max_db, 10.0)
        self.assertEqual(spec.native_to_raw(-30), 323)
        self.assertEqual(spec.raw_to_native(423), -20.0)

    def test_overrides(self) -> None:
        spec = m.resolve_row({"index": 9, "parameter": "Component:X:Y:1:1:Threshold", "min": -90, "max": 0, "scale": 1, "name": "Thr", "unit": "dB"})
        self.assertEqual((spec.name, spec.scale), ("Thr", 1.0))
        self.assertEqual(spec.native_to_raw(-40), -40)

    def test_step(self) -> None:
        spec = m.resolve_row({"index": 2, "parameter": "Component:Sub:Fader:1:1:Level", "min": -13801, "max": 1000, "type": "db", "step": 3})
        self.assertEqual(spec.step, 3)
        self.assertEqual(spec.native_to_raw(-7.01), -600)
        self.assertEqual(spec.native_to_raw(-138.01), -13800)

    def test_errors(self) -> None:
        cases = [
            ({"index": 0}, "invalid_index"),
            ({"index": 1, "parameter": "C:A:B:1:1:Level", "min": -90, "max": 0, "step": 0}, "invalid_step"),
            ({"index": 300}, "invalid_index"),
            ({"index": 1, "parameter": "C:A:B:1:1:Level", "min": 5, "max": 1}, "min_not_below_max"),
            ({"index": 1, "parameter": "C:A:B:1:1:Gain"}, "min_max_required"),
            ({"index": 1, "function": "level_meter", "control": "number"}, "meter_control"),
            ({"index": 1, "parameter": "C:A:B:1:1:Level", "control": "media_player"}, "min_max_required"),
        ]
        for row, key in cases:
            with self.subTest(key=key):
                with self.assertRaises(m.RowError) as ctx:
                    m.resolve_row(row)
                self.assertEqual(ctx.exception.key, key)

    def test_duplicate_index(self) -> None:
        with self.assertRaises(m.RowError) as ctx:
            m.resolve_rows([USER_ROWS[0], USER_ROWS[0]])
        self.assertEqual((ctx.exception.key, ctx.exception.row), ("duplicate_index", 2))


if __name__ == "__main__":
    unittest.main()
