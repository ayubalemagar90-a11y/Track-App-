import json
import tempfile
import unittest
from pathlib import Path

from dailyfit_storage import (SCHEMA_VERSION, atomic_copy_file, atomic_save_json, inspect_data_integrity,
                              load_json_with_recovery, merge_and_validate, prune_daily_backups)


DEFAULTS = {
    "data_schema_version": 2,
    "quiet_hours": {"enabled": False, "start": "21:00", "end": "07:00"},
    "tasks": [],
    "activities": ["Water (mL)"],
    "study_subjects": [],
    "exam_results": [],
    "reminder_history": [],
    "update_history": [],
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

    def test_atomic_copy_preserves_exact_source_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.json"
            target = root / "nested" / "safety-copy.json"
            content = b'{"note":"\xe0\xa4\xa8\xe0\xa5\x87\xe0\xa4\xaa\xe0\xa4\xbe\xe0\xa4\xb2\xe0\xa5\x80"}\n'
            source.write_bytes(content)
            atomic_copy_file(source, target)
            self.assertEqual(target.read_bytes(), content)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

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
            self.assertEqual(data["data_schema_version"], SCHEMA_VERSION)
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

    def test_saved_clock_preference_and_empty_exam_list_are_preserved(self):
        defaults = {"time_format": "12h", "data_schema_version": 5,
                    "exam_countdowns": [{"id": "default", "title": "Second Terminal",
                                         "date": "2026-12-21", "exam_time": "", "created_at": ""}]}
        merged = merge_and_validate(defaults, {
            "time_format": "24h", "data_schema_version": 4, "exam_countdowns": [],
        })
        self.assertEqual(merged["time_format"], "24h")
        self.assertEqual(merged["exam_countdowns"], [])

    def test_nested_dates_and_list_items_are_quarantined(self):
        merged = merge_and_validate({"tasks": [], "calendar_events": [], "calendar_categories": ["Other"]}, {
            "tasks": [{"id": "one", "depends_on": ["two", 7],
                       "subtasks": [{"title": "Read", "done": False, "due": 20261208}]}],
            "calendar_events": [{"id": "event", "date": "2026-12-08", "exceptions": ["2026-12-09", 4]}],
            "calendar_categories": ["School", False],
        })
        self.assertEqual(merged["tasks"][0]["depends_on"], ["two"])
        self.assertNotIn("due", merged["tasks"][0]["subtasks"][0])
        self.assertEqual(merged["calendar_events"][0]["exceptions"], ["2026-12-09"])
        self.assertEqual(merged["calendar_categories"], ["School"])
        self.assertEqual(len(merged["recovery_quarantine"]), 4)

    def test_reminder_and_update_history_records_are_validated(self):
        merged = merge_and_validate(DEFAULTS, {
            "reminder_history": [{"at": "2026-12-08T10:00:00", "title": "Task due", "message": "Read"},
                                 {"at": 42, "title": "Bad", "message": "Bad"}],
            "update_history": [{"version": "0.5.0", "installed_at": "2026-12-08T10:00", "notes": "Ready"},
                               {"version": [], "notes": "bad"}],
        })
        self.assertEqual(len(merged["reminder_history"]), 2)
        self.assertNotIn("at", merged["reminder_history"][1])
        self.assertEqual(merged["update_history"][1], {"notes": "bad"})
        self.assertEqual(len(merged["recovery_quarantine"]), 2)

    def test_exam_countdowns_keep_valid_bs_converted_dates_and_quarantine_bad_fields(self):
        merged = merge_and_validate({"exam_countdowns": []}, {
            "exam_countdowns": [
                {"id": "terminal", "title": "Second Terminal", "date": "2026-12-21",
                 "exam_time": "08:30", "created_at": ""},
                {"id": "bad", "title": "Broken", "date": "2026-12-22", "exam_time": 830},
            ],
        })
        self.assertEqual(len(merged["exam_countdowns"]), 2)
        self.assertEqual(merged["exam_countdowns"][0]["date"], "2026-12-21")
        self.assertNotIn("exam_time", merged["exam_countdowns"][1])
        self.assertEqual(len(merged["recovery_quarantine"]), 1)

    def test_integrity_scan_reports_safe_findings_without_mutating_records(self):
        saved = {"tasks": [{"id": "same", "title": "Private title", "due": "not-a-date"},
                           {"id": "same", "title": "Private title"}],
                 "recovery_quarantine": [{"key": "tasks[0].due", "value": "secret"}]}
        before = json.dumps(saved, sort_keys=True)
        findings = inspect_data_integrity(saved)
        joined = " ".join(findings)
        self.assertIn("duplicate record IDs", joined)
        self.assertIn("invalid due date", joined)
        self.assertIn("need review", joined)
        self.assertNotIn("Private title", joined)
        self.assertEqual(json.dumps(saved, sort_keys=True), before)

    def test_backup_retention_removes_only_old_dated_automatic_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
                (root / f"DailyFit-{day}.json").write_text("{}", encoding="utf-8")
            protected = (root / "DailyFit-before-migration-2026.json")
            protected.write_text("{}", encoding="utf-8")
            invalid_date = root / "DailyFit-2026-02-31.json"
            invalid_date.write_text("{}", encoding="utf-8")

            self.assertEqual(prune_daily_backups(root, 2, dry_run=True), 1)
            self.assertTrue((root / "DailyFit-2026-12-01.json").exists())
            removed = prune_daily_backups(root, 2)

            self.assertEqual(removed, 1)
            self.assertFalse((root / "DailyFit-2026-12-01.json").exists())
            self.assertTrue((root / "DailyFit-2026-12-03.json").exists())
            self.assertTrue(protected.exists())
            self.assertTrue(invalid_date.exists())


if __name__ == "__main__":
    unittest.main()
