import unittest
from datetime import date

from dailyfit_study import chapter_progress, parse_mark, study_totals, subject_totals


class StudyTests(unittest.TestCase):
    def test_mark_validation_accepts_decimals_and_rejects_out_of_range(self):
        self.assertEqual(parse_mark("17.5", "20"), (17.5, 20.0))
        with self.assertRaises(ValueError):
            parse_mark("21", "20")
        with self.assertRaises(ValueError):
            parse_mark("1", "0")
        with self.assertRaises(ValueError):
            parse_mark("nan", "20")
        with self.assertRaises(ValueError):
            parse_mark("5", "inf")

    def test_chapter_progress_can_be_filtered_by_subject(self):
        records = [
            {"subject": "Math", "done": True},
            {"subject": "Math", "done": False},
            {"subject": "Science", "done": True},
        ]
        self.assertEqual(chapter_progress(records), (2, 3))
        self.assertEqual(chapter_progress(records, "Math"), (1, 2))

    def test_study_totals_ignore_malformed_rows_and_dates(self):
        logs = {
            "2026-12-08": [{"minutes": 30}, {"minutes": "10"}, "bad"],
            "2026-12-03": [{"minutes": 45}],
            "2026-12-01": [{"minutes": 15}],
            "not-a-date": [{"minutes": 100}],
        }
        self.assertEqual(study_totals(logs, date(2026, 12, 8)),
                         {"today": 40, "week": 85, "month": 100})

    def test_subject_totals_group_minutes(self):
        logs = {"2026-12-08": [
            {"subject": "Math", "minutes": 25},
            {"subject": "Math", "minutes": 30},
            {"minutes": 10},
        ]}
        self.assertEqual(subject_totals(logs), {"Math": 55, "Unassigned": 10})


if __name__ == "__main__":
    unittest.main()
