import unittest
from datetime import date, datetime

from dailyfit_advanced import (
    blocking_dependencies,
    completion_rate,
    due_reviews,
    exam_countdown,
    format_exam_time_12h,
    export_ics,
    goal_projection,
    import_ics,
    parse_closure_csv,
    parse_exam_time_12h,
    parse_flashcards_csv,
    parse_task_csv,
    priority_matrix,
    printable_html,
    review_interval,
    schedule_conflicts,
    task_csv,
    workload_by_day,
    would_create_dependency_cycle,
    word_count,
)


class AdvancedFeatureTests(unittest.TestCase):
    def test_exam_countdown_has_live_days_hours_minutes_and_seconds(self):
        now = datetime(2026, 12, 8, 10, 0, 0)
        timed = exam_countdown("2026-12-08", "10:01", now)
        self.assertEqual(timed["seconds"], 60)
        self.assertTrue(timed["is_today"])
        self.assertFalse(timed["started"])
        date_only = exam_countdown("2026-12-10", "", now)
        self.assertEqual(date_only["seconds"], 38 * 60 * 60)
        self.assertEqual(date_only["days"], 1)
        self.assertEqual(date_only["hours"], 14)
        self.assertEqual(date_only["minutes"], 0)
        self.assertEqual(date_only["remaining_seconds"], 0)
        self.assertFalse(date_only["has_time"])
        self.assertFalse(date_only["started"])

    def test_exam_time_input_and_display_use_12_hour_am_pm(self):
        self.assertEqual(parse_exam_time_12h("8:05 PM"), "20:05")
        self.assertEqual(parse_exam_time_12h("12:00 AM"), "00:00")
        self.assertEqual(parse_exam_time_12h("12:00 PM"), "12:00")
        self.assertEqual(format_exam_time_12h("20:05"), "8:05 PM")
        with self.assertRaises(ValueError):
            parse_exam_time_12h("20:05")

    def test_review_intervals_adjust_from_how_well_topic_was_remembered(self):
        self.assertEqual(review_interval("Hard", 14), 1)
        self.assertEqual(review_interval("Okay", 3), 6)
        self.assertEqual(review_interval("Easy", 7), 21)
        with self.assertRaises(ValueError):
            review_interval("maybe", 3)

    def test_due_reviews_includes_mastered_topics_that_need_recall(self):
        chapters = [
            {"title": "Fractions", "done": True, "next_review": "2026-12-01"},
            {"title": "Geometry", "done": False, "next_review": "2026-12-09"},
            {"title": "Algebra", "done": False, "next_review": "bad"},
        ]
        self.assertEqual([row["title"] for row in due_reviews(chapters, date(2026, 12, 8))], ["Fractions"])

    def test_task_dependency_cycles_are_rejected_and_blockers_are_named(self):
        tasks = [
            {"id": "a", "title": "Write", "status": "Pending", "depends_on": ["b"]},
            {"id": "b", "title": "Research", "status": "In progress", "depends_on": []},
        ]
        self.assertTrue(would_create_dependency_cycle(tasks, "b", ["a"]))
        self.assertFalse(would_create_dependency_cycle(tasks, "b", []))
        self.assertEqual(blocking_dependencies(tasks, tasks[0]), ["Research"])

    def test_deadline_workload_and_conflict_helpers_ignore_bad_rows(self):
        tasks = [
            {"due": "2026-12-09", "estimate_minutes": 45, "status": "Pending"},
            {"due": "2026-12-09", "estimate_minutes": 30, "status": "Pending"},
            {"due": "2026-12-10", "estimate_minutes": 100, "status": "Done"},
            {"due": "bad", "estimate_minutes": 80, "status": "Pending"},
        ]
        totals = workload_by_day(tasks, date(2026, 12, 8), 3)
        self.assertEqual(totals[1]["minutes"], 75)
        self.assertEqual(totals[2]["minutes"], 0)
        conflicts = schedule_conflicts([
            {"date": "2026-12-08", "start": "10:00", "duration_minutes": 60, "title": "Math"},
            {"date": "2026-12-08", "start": "10:30", "duration_minutes": 40, "title": "Science"},
            {"date": "2026-12-08", "start": "12:00", "duration_minutes": 30, "title": "Reading"},
        ])
        self.assertEqual(conflicts, [("Math", "Science")])

    def test_completion_rate_and_goal_projection(self):
        tasks = [
            {"due": "2026-12-08", "completed_at": "2026-12-08T10:00:00"},
            {"due": "2026-12-07", "completed_at": "2026-12-08T10:00:00"},
            {"due": "2026-12-09", "status": "Pending"},
        ]
        self.assertEqual(completion_rate(tasks, date(2026, 12, 1)), (1, 2, 50.0))
        self.assertEqual(goal_projection(100, 40, 10), 6)
        self.assertIsNone(goal_projection(100, 40, 0))

    def test_priority_matrix_is_read_only_and_groups_by_due_and_importance(self):
        tasks = [
            {"id": "1", "title": "Exam", "due": "2026-12-09", "subject": "Exam", "status": "Pending"},
            {"id": "2", "title": "Math", "due": "2026-12-20", "priority": "High", "status": "Pending"},
            {"id": "3", "title": "Later", "due": "2026-12-20", "priority": "Normal", "status": "Pending"},
            {"id": "4", "title": "Done", "due": "2026-12-08", "priority": "High", "status": "Done"},
        ]
        groups = priority_matrix(tasks, date(2026, 12, 8))
        self.assertEqual([task["title"] for task in groups["Urgent and important"]], ["Exam"])
        self.assertEqual([task["title"] for task in groups["Important"]], ["Math"])
        self.assertEqual([task["title"] for task in groups["Later"]], ["Later"])
        self.assertEqual(len(tasks), 4)

    def test_ics_round_trip_preserves_recurrence_category_and_exceptions(self):
        events = [{"id": "weekly-1", "title": "Study, review", "date": "2026-12-08", "time": "14:30",
                   "description": "Bring notes; chapter 2", "all_day": False, "repeat": "Weekly",
                   "category": "School", "exceptions": ["2026-12-15"], "color": "#a78bfa"}]
        decoded = import_ics(export_ics(events))
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0]["title"], events[0]["title"])
        self.assertEqual(decoded[0]["date"], events[0]["date"])
        self.assertEqual(decoded[0]["time"], events[0]["time"])
        self.assertEqual(decoded[0]["repeat"], "Weekly")
        self.assertEqual(decoded[0]["category"], "School")
        self.assertEqual(decoded[0]["exceptions"], ["2026-12-15"])

    def test_csv_imports_validate_dates_and_keep_unicode_text(self):
        flashcards = parse_flashcards_csv("subject,question,answer\nMath,What is २+२?,४\n")
        self.assertEqual(flashcards[0]["answer"], "४")
        self.assertEqual(parse_closure_csv("date,school\n2026-12-25,closed\n"), ["2026-12-25"])
        tasks = parse_task_csv("title,due,estimate_minutes\nRead,2026-12-10,20\n")
        self.assertEqual(tasks[0]["estimate_minutes"], 20)
        self.assertTrue(task_csv(tasks).startswith("title,due,subject"))
        with self.assertRaises(ValueError):
            parse_task_csv("title,due\nEssay,not-a-date\n")

    def test_note_preview_helpers_count_words_and_escape_html(self):
        self.assertEqual(word_count("One small study-list, today!"), 4)
        html = printable_html("<unsafe>", [("Topic", "<script>alert(1)</script>")])
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)


if __name__ == "__main__":
    unittest.main()
