"""Tests for the pure protocol helpers (examples taken from the V3.1 spec)."""

from __future__ import annotations

import unittest

from dme_lib import protocol as p


class ParseTests(unittest.TestCase):
    """Parsing lines received from the DME."""

    def test_ack(self) -> None:
        self.assertEqual(p.parse_line("SPR OK\n"), p.Ack("SPR", True))
        self.assertEqual(p.parse_line("GVL ERR"), p.Ack("GVL", False))

    def test_prm_vol(self) -> None:
        prm = p.parse_line("PRM 0 3 -2000")
        self.assertEqual((prm.kind, prm.index, prm.value), ("PRM", 3, -2000))
        self.assertEqual(p.parse_line("PRM 0 3 2000.000000").value, 2000)
        self.assertEqual(p.parse_line("PRM 0 3 31.500000").value, 31.5)
        vol = p.parse_line("VOL 0 4 423\r\n")
        self.assertEqual((vol.kind, vol.index, vol.value), ("VOL", 4, 423))
        self.assertEqual(vol.key, ("VOL", 4))

    def test_prm_without_reserved(self) -> None:
        prm = p.parse_line("PRM 5 -3000")
        self.assertEqual((prm.index, prm.value), (5, -3000))

    def test_prm_index_zero_value(self) -> None:
        # "PRM 0 1 0" - reserved 0, index 1, value 0
        prm = p.parse_line("PRM 0 1 0")
        self.assertEqual((prm.index, prm.value), (1, 0))

    def test_scene(self) -> None:
        self.assertEqual(p.parse_line("SCN 0 8").scene, 8)
        csn = p.parse_line("CSN 0 0")
        self.assertEqual((csn.kind, csn.scene), ("CSN", 0))

    def test_scene_name_both_formats(self) -> None:
        a = p.parse_line("SNM 4 Scene 004")
        self.assertEqual((a.scene, a.name), (4, "Scene 004"))
        b = p.parse_line("SNM 0 4 Scene 004")
        self.assertEqual((b.scene, b.name), (4, "Scene 004"))
        c = p.parse_line("SNM 4 ")
        self.assertEqual((c.scene, c.name), (4, ""))
        d = p.parse_line("SNM 0 12 0 dB Night")
        self.assertEqual((d.scene, d.name), (12, "0 dB Night"))

    def test_mute(self) -> None:
        self.assertFalse(p.parse_line("MUTE 0 OFF").mute)
        self.assertTrue(p.parse_line("MUTE 0 ON").mute)

    def test_meter(self) -> None:
        m = p.parse_line("MTR 0 5 CUR -13801 -2000 -3000 -13801 HOLD -13801 -1500 -2800 -13801")
        self.assertEqual(m.index, 5)
        self.assertEqual(m.current, (-13801, -2000, -3000, -13801))
        self.assertEqual(m.hold, (-13801, -1500, -2800, -13801))
        detector = p.parse_line("MTR 0 4 CUR 1 HOLD 1")
        self.assertEqual(detector.current, (1,))

    def test_unknown_and_empty(self) -> None:
        self.assertIsNone(p.parse_line(""))
        self.assertIsNone(p.parse_line("GPR 0 5"))  # echo of our own command

    def test_malformed(self) -> None:
        with self.assertRaises(p.DmeProtocolError):
            p.parse_line("PRM 0 x 5")


class CommandTests(unittest.TestCase):
    """Encoding commands."""

    def test_encode(self) -> None:
        self.assertEqual(p.set_parameter(5, -3000).encode(), b"SPR 0 5 -3000\n")
        self.assertEqual(p.set_parameter(6, 323, curve=True).encode(), b"SVL 0 6 323\n")
        self.assertEqual(p.get_parameter(6, curve=True).encode(), b"GVL 0 6\n")
        self.assertEqual(p.set_parameter_relative(6, -10, curve=True).encode(), b"RSVL 0 6 -10\n")
        self.assertEqual(p.recall_scene(4).encode(), b"RSC 0 4\n")
        self.assertEqual(p.get_current_scene().encode(), b"GCS 0\n")
        self.assertEqual(p.start_cyclic_meter(1).encode(), b"GCMT 0 1 0\n")
        self.assertEqual(p.set_meter_cycle(10).encode(), b"SMC 0 50\n")

    def test_reply_keys(self) -> None:
        self.assertEqual(p.set_parameter(5, 0).reply_key, ("PRM", 5))
        self.assertEqual(p.get_scene_name(3).reply_key, ("SNM", 3))
        self.assertIsNone(p.stop_cyclic_meter(1).reply_key)

    def test_index_range(self) -> None:
        with self.assertRaises(ValueError):
            p.set_parameter(0, 0)
        with self.assertRaises(ValueError):
            p.get_parameter(257)

    def test_raw(self) -> None:
        self.assertEqual(p.raw_command("echo 0 on").encode(), b"ECHO 0 on\n")
        with self.assertRaises(ValueError):
            p.raw_command("")


class CurveTests(unittest.TestCase):
    """Fader curve tables from the spec appendix."""

    def test_0db_table_spot_checks(self) -> None:
        expected = {
            0: -13801, 1: -13800, 2: -13600, 3: -13400, 4: -13300, 35: -10200,
            36: -10150, 63: -8800, 64: -8750, 83: -7800, 84: -7780, 173: -6000,
            223: -5000, 224: -4990, 323: -4000, 423: -3000, 424: -2995, 623: -2000,
            823: -1000, 1023: 0,
        }
        for pos, cdb in expected.items():
            self.assertEqual(p.CURVE_0DB[pos], cdb, pos)

    def test_10db_table_spot_checks(self) -> None:
        expected = {
            0: -13801, 1: -13800, 2: -13500, 15: -9600, 16: -9500, 33: -7800,
            34: -7780, 123: -6000, 223: -4000, 224: -3990, 323: -3000, 413: -2100,
            423: -2000, 424: -1995, 623: -1000, 823: 0, 1023: 1000,
        }
        for pos, cdb in expected.items():
            self.assertEqual(p.CURVE_10DB[pos], cdb, pos)

    def test_monotonic(self) -> None:
        for table in (p.CURVE_0DB, p.CURVE_10DB):
            self.assertTrue(all(a < b for a, b in zip(table, table[1:])))

    def test_round_trip(self) -> None:
        self.assertEqual(p.db_to_curve_position(-30, 10), 323)
        self.assertEqual(p.db_to_curve_position(-20, 0), 623)
        self.assertEqual(p.db_to_curve_position(10, 10), 1023)
        self.assertEqual(p.db_to_curve_position(-200, 10), 0)
        self.assertEqual(p.curve_position_to_db(413, 10), -21.0)
        for pos in range(1, 1024):
            self.assertEqual(p.db_to_curve_position(p.curve_position_to_db(pos, 10), 10), pos)

    def test_meter_to_db(self) -> None:
        self.assertIsNone(p.meter_to_db(-13801))
        self.assertEqual(p.meter_to_db(-2000), -20.0)


if __name__ == "__main__":
    unittest.main()
