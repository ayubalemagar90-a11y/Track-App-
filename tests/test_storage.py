import json
import tempfile
import unittest
from pathlib import Path

from dailyfit_storage import atomic_save_json, load_json_with_recovery, merge_and_validate


DEFAULTS = {
    "data_schema_version": 2,
    "quiet_hours": {"enabled": False, "start": "21:00", "end": "07:00"},
    "tasks": [],
    "activities": ["Water (mL)"],
    "study_subjects": [],
    "exam_results": [],
    "weekday_schedule": ["08:00 | Study"],
}


class StorageTests(unittest.TestCase):
    def test_merge_keeps_unknown_fields_and_quarantines_bad_values(self):
        merged = merge_and_validate(DEFAULTS, {
            "quiet_hours": ["not", "a", "mapping"],
            "tasks": [{"title": "Math"}, "invalid row"],
            "future_setting": {"keep": True},
        })
        self.assertEqual(merged["quiet_hours"], DEFAULTS["quiet_hours"])
        self.assertEqual(merged["tasks"], [{"title": "Math"}])
        self.assertEqual(merged["future_setting"], {"keep": True})
        self.assertEqual(len(merged["recovery_quarantine"]), 2)

    def test_record_fields_and_nested_subtasks_are_checked(self):
        merged = merge_and_validate(DEFAULTS, {
            "tasks": [{"title": 42, "due": [], "subtasks": ["bad", {"title": "Read", "done": "yes"}]}],
            "study_subjects": ["Math", 123],
            "exam_results": [{"title": "Test", "score": float("inf")}],
        })
        task = merged["tasks"][0]
        self.assertNotIn("title", task)
        self.assertNotIn("due", task)
        self.assertEqual(task["subtasks"], [{"title": "Read"}])
        self.assertEqual(merged["study_subjects"], ["Math"])
        self.assertNotIn("score", merged["exam_results"][0])
        self.assertGreaterEqual(len(merged["recovery_quarantine"]), 6)

    def test_atomic_save_writes_valid_utf8_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nested" / "data.json"
            atomic_save_json(path, {"note": "नेपाली note"})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"note": "नेपाली note"})
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_corrupt_file_is_preserved_and_valid_backup_is_restored(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_file = root / "data.json"
            backup_dir = root / "backups"
            backup_dir.mkdir()
            data_file.write_text('{broken json', encoding="utf-8")
            backup = backup_dir / "DailyFit-2026-12-07.json"
            backup.write_text(json.dumps({"weekday_schedule": ["09:00 | Homework"]}), encoding="utf-8")

            data, notice = load_json_with_recovery(data_file, backup_dir, DEFAULTS)

            self.assertEqual(data["weekday_schedule"], ["09:00 | Homework"])
            self.assertIn("Recovered data", notice)
            self.assertIn("safety copy", notice)
            self.assertTrue(data_file.exists())
            self.assertTrue(list(backup_dir.glob("DailyFit-corrupt-*.json")))
            self.assertEqual(json.loads(data_file.read_text(encoding="utf-8"))["weekday_schedule"],
                             ["09:00 | Homework"])

    def test_migration_saves_original_copy_before_updating_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_file = root / "data.json"
            backup_dir = root / "backups"
            original = '{"tasks": [], "custom": "keep me"}'
            data_file.write_text(original, encoding="utf-8")

            data, notice = load_json_with_recovery(data_file, backup_dir, DEFAULTS)

            self.assertEqual(data["custom"], "keep me")
            self.assertEqual(data["data_schema_version"], 2)
            self.assertIn("safety copy", notice)
            copies = list(backup_dir.glob("DailyFit-before-migration-*.json"))
            self.assertEqual(len(copies), 1)
            self.assertEqual(copies[0].read_text(encoding="utf-8"), original)

    def test_existing_user_schedule_is_preserved_during_defaults_merge(self):
        saved = {
            "weekday_schedule": ["18:00 | Taekwondo"],
            "activities": ["Water (mL)", "Reading pages"],
        }
        merged = merge_and_validate(DEFAULTS, saved)
        self.assertEqual(merged["weekday_schedule"], saved["weekday_schedule"])
        self.assertEqual(merged["activities"], saved["activities"])


if __name__ == "__main__":
    unittest.main()
