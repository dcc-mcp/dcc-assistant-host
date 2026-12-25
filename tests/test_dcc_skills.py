"""DCC skill discovery must remain scoped to the current composer."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dcc_assistant_host import desktop  # noqa: E402


def project(rows):
    raw = {
        "skills": [
            {"id": "blender-scene", "label": "Scene"},
            {"id": "blender-camera", "label": "Cameras"},
        ],
        "dccSkills": rows,
    }
    return desktop._composer(raw, {}, None, None)


class TestDccSkills(unittest.TestCase):
    def test_catalog_discloses_only_state_and_explicit_choices(self):
        result = project(
            [
                {"id": "blender-scene", "status": "loaded", "selectable": True, "path": "private"},
                {"id": "blender-camera", "status": "discovered", "selectable": True},
                {"id": "blender-export", "status": "loaded", "selectable": True},
            ]
        )
        self.assertEqual(
            result["dccSkills"],
            [
                {"id": "blender-scene", "status": "loaded", "selectable": True},
                {"id": "blender-camera", "status": "discovered", "selectable": True},
                {"id": "blender-export", "status": "loaded", "selectable": False},
            ],
        )
        self.assertEqual(
            [item["id"] for item in result["skills"]], ["blender-scene", "blender-camera"]
        )

    def test_ambiguous_and_unavailable_choices_are_removed(self):
        rows = [
            {"id": "blender-scene", "status": "loaded", "selectable": True},
            {"id": "blender-scene", "status": "discovered", "selectable": True},
            {"id": "blender-camera", "status": ["invalid"], "selectable": True},
            {"id": "../other", "status": "loaded", "selectable": True},
            None,
        ]
        result = project(rows)
        self.assertEqual(result["skills"], [])
        self.assertEqual(
            [row["status"] for row in result["dccSkills"]], ["unavailable", "unavailable"]
        )
        self.assertFalse(any(row["selectable"] for row in result["dccSkills"]))

    def test_string_true_cannot_enable_a_read_and_legacy_data_remains_supported(self):
        result = project([{"id": "blender-camera", "status": "loaded", "selectable": "true"}])
        self.assertEqual(result["skills"], [{"id": "blender-scene", "label": "Scene"}])
        self.assertNotIn("dccSkills", project(None))
        self.assertEqual(len(project(None)["skills"]), 2)
        absent = desktop._composer(
            {"skills": [{"id": "blender-scene", "label": "Scene"}]}, {}, None, None
        )
        self.assertNotIn("dccSkills", absent)
        self.assertEqual([item["id"] for item in absent["skills"]], ["blender-scene"])

    def test_invalid_or_oversized_inventory_fails_closed(self):
        for invalid in ("invalid", {"id": "blender-scene"}, 123):
            result = project(invalid)
            self.assertEqual(result["skills"], [])
            self.assertNotIn("dccSkills", result)
            options = desktop._TurnOptions(result, set())
            with self.assertRaises(ValueError):
                options.select(
                    {"referenceSessionIds": [], "skillIds": ["blender-scene"], "attachments": []}
                )
        oversized = [{"id": "blender-scene", "status": "unavailable", "selectable": False}] + [
            {"id": "skill-{0}".format(index), "status": "discovered", "selectable": False}
            for index in range(1024)
        ]
        result = project(oversized)
        self.assertEqual(result["skills"], [])
        self.assertNotIn("dccSkills", result)

    def test_invalid_inventory_id_removes_matching_legacy_skill(self):
        raw = {
            "skills": [
                {"id": "blender-scene", "label": "Scene"},
                {"id": "../other", "label": "Other"},
            ],
            "dccSkills": [
                {"id": "blender-scene", "status": "loaded", "selectable": True},
                {"id": "../other", "status": "unavailable", "selectable": False},
            ],
        }
        result = desktop._composer(raw, {}, None, None)
        self.assertEqual([item["id"] for item in result["skills"]], ["blender-scene"])
        self.assertEqual([row["id"] for row in result["dccSkills"]], ["blender-scene"])
        options = desktop._TurnOptions(result, set())
        with self.assertRaises(ValueError):
            options.select({"referenceSessionIds": [], "skillIds": ["../other"], "attachments": []})
