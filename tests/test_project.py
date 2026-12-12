"""Tests for importing DME Designer project files."""

from __future__ import annotations

import unittest

from dme_lib import params, project as p

# (index, function, component, element, parameter number, min, max): the user's DME24N.
CONTROLS = [
    (0, 1, "Main", 0, 0, "-13801", "1000"),
    (1, 1, "Sub", 0, 0, "-13801", "1000"),
    (2, 1, "Speaker Processor Sub", 2, 2, "20.000000", "20000.000000"),
    (3, 2, "Audio Detector", 0, 0, None, None),
    (4, 1, "Audio Detector", 0, 0, "-90", "0"),
    (5, 1, "Speaker Processor Sub", 4, 0, "0", "112"),
    (6, 1, "Speaker Processor Sub", 4, 1, "20.000000", "20000.000000"),
    (7, 1, "Speaker Processor Sub", 4, 2, "-1800", "1800"),
    (8, 1, "Speaker Processor Sub", 4, 7, "0", "1"),
]
COMPONENTS = {
    "Main": "Fader",
    "Sub": "Fader",
    "Speaker Processor Sub": "SpeakerProcessor",
    "Audio Detector": "AudioDetector",
}


def _control(index, func, component, element, number, low, high) -> str:
    limits = f"<Min><Val>{low}</Val></Min><Max><Val>{high}</Val></Max><Type>0</Type>" if low else ""
    return (
        f"<ExternalControl><Func>{func}</Func><Index>{index}</Index><PrmID><CptGUID>{{{component}}}</CptGUID>"
        f"<ElmNo>{element}</ElmNo><X>0</X><Y>0</Y><PrmNo>{number}</PrmNo></PrmID>{limits}</ExternalControl>"
    )


def make_project(devices=("DME24N",), controls=CONTROLS, password="", key_start=0) -> bytes:
    """Build a scrambled project file with the structure DME Designer writes."""
    cpts = "".join(
        f"<Cpt><GUID>{{{name}}}</GUID><Name>{name}</Name><DBSpec><DatabaseName>{kind}</DatabaseName></DBSpec></Cpt>"
        for name, kind in COMPONENTS.items()
    )
    table = "".join(_control(*control) for control in controls)
    dsps = "".join(f"<DSP><GUID>{{{d}}}</GUID><Name>{d}</Name></DSP>" for d in devices)
    configs = "".join(
        f"<DSPConfig><DSPGUID>{{{d}}}</DSPGUID><CptMap>{cpts}</CptMap>"
        f"<ExternalControlMap>{table}</ExternalControlMap></DSPConfig>"
        for d in devices
    )
    xml = (
        "<!DOCTYPE DME>\n<FileInfo>\n<FileHeader>DME Designer:ProjectFile:{0}</FileHeader>"
        f"<FileSecurity><Password>{password}</Password></FileSecurity><Main><DSPMap>{dsps}</DSPMap>"
        f"<ZoneConfig><Name>Configuration1</Name>{configs}</ZoneConfig></Main></FileInfo>"
    )
    return p.scramble(xml.encode() + b"\xb4\xbf52", key_start)


class ProjectTests(unittest.TestCase):
    """Reading the setup list."""

    def test_rows_match_dme_designer(self) -> None:
        [(label, rows)] = p.read_project(make_project())
        self.assertEqual(label, "DME24N (Configuration1)")
        self.assertEqual(
            [(r["index"], r["parameter"], r.get("min"), r.get("max"), r["type"]) for r in rows],
            [
                (1, "Component:Main:Fader:1:1:Level", "-13801", "1000", "db"),
                (2, "Component:Sub:Fader:1:1:Level", "-13801", "1000", "db"),
                (3, "Component:Speaker Processor Sub:Band:1:1:LPFFrequency", "20", "20000", "none"),
                (4, "Component:Audio Detector", None, None, "none"),
                (5, "Component:Audio Detector:Detect:1:1:Threshold", "-90", "0", "none"),
                (6, "Component:Speaker Processor Sub:PEQ:1:1:Q", "0", "112", "none"),
                (7, "Component:Speaker Processor Sub:PEQ:1:1:Frequency", "20", "20000", "none"),
                (8, "Component:Speaker Processor Sub:PEQ:1:1:Gain", "-1800", "1800", "none"),
                (9, "Component:Speaker Processor Sub:Element 4:1:1:Element 4 Parameter 7", "0", "1", "none"),
            ],
        )
        specs = params.resolve_rows(rows)
        self.assertEqual(specs[3].control, "binary_sensor")
        gain = specs[7]
        self.assertEqual((gain.min, gain.max, gain.step, gain.native_to_raw(-6.5)), (-18, 18, 0.1, -650))
        self.assertEqual(specs[8].name, "Speaker Processor Sub Element 4 Parameter 7")

    def test_key_position_changes_with_every_save(self) -> None:
        expected = p.read_project(make_project())
        for start in range(64):
            self.assertEqual(p.read_project(make_project(key_start=start)), expected)

    def test_several_devices(self) -> None:
        devices = p.read_project(make_project(devices=("A", "B")))
        self.assertEqual([label for label, _ in devices], ["A (Configuration1)", "B (Configuration1)"])

    def test_errors(self) -> None:
        cases = [
            (b"not a project", "invalid_project"),
            (make_project()[:600], "invalid_project"),
            (make_project(password="x"), "protected_project"),
            (make_project(controls=[]), "empty_project"),
        ]
        for data, key in cases:
            with self.subTest(key=key), self.assertRaises(p.ProjectError) as ctx:
                p.read_project(data)
            self.assertEqual(ctx.exception.key, key)

    def test_merge_keeps_user_settings(self) -> None:
        [(_, rows)] = p.read_project(make_project())
        old = {**rows[1], "index": 9, "max": "100", "step": 1, "control": "media_player", "type": "none"}
        merged = p.merge_rows(rows, [old])
        self.assertEqual(merged[1], {**old, "index": 2, "type": "db"})
        self.assertEqual(merged[0], rows[0])


if __name__ == "__main__":
    unittest.main()
