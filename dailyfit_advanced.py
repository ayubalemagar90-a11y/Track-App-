"""Offline helpers for DailyFit's advanced planner and study tools."""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, time, timedelta, timezone
from html import escape
from typing import Any, Iterable


def exam_countdown(due: str, exam_time: str = "", now: datetime | None = None) -> dict[str, Any] | None:
    """Return a local countdown for a date-only or date-and-time exam entry."""
    try:
        exam_day = date.fromisoformat(str(due))
    except (TypeError, ValueError):
        return None
    current = now or datetime.now()
    if exam_time:
        try:
            parsed_time = time.fromisoformat(str(exam_time))
        except (TypeError, ValueError):
            return None
        target = datetime.combine(exam_day, parsed_time)
        seconds = int((target - current).total_seconds())
        remaining = max(0, seconds)
        return {"target": target, "seconds": seconds, "days": remaining // 86400,
                "hours": (remaining % 86400) // 3600,
                "minutes": (remaining % 3600) // 60,
                "remaining_seconds": remaining % 60, "started": seconds < 0,
                "is_today": exam_day == current.date(), "has_time": True}
    target = datetime.combine(exam_day, time.min)
    seconds = int((target - current).total_seconds())
    remaining = max(0, seconds)
    return {"target": target, "seconds": seconds, "days": remaining // 86400,
            "hours": (remaining % 86400) // 3600,
            "minutes": (remaining % 3600) // 60,
            "remaining_seconds": remaining % 60,
            "started": exam_day < current.date(), "is_today": exam_day == current.date(),
            "has_time": False}


def parse_exam_time_12h(value: str) -> str:
    """Parse a user-facing 12-hour exam time into the local HH:MM storage form."""
    return datetime.strptime(str(value).strip(), "%I:%M %p").strftime("%H:%M")


def format_exam_time_12h(value: str) -> str:
    """Display a stored local time in 12-hour form with an AM/PM suffix."""
    parsed = time.fromisoformat(str(value))
    return parsed.strftime("%I:%M %p").lstrip("0")


def review_interval(outcome: str, current_interval: int = 0) -> int:
    """Choose a simple, editable spaced-review interval after a learner's rating."""
    current = max(0, min(365, int(current_interval or 0)))
    choice = str(outcome).strip().casefold()
    if choice in {"hard", "again", "difficult"}:
        return 1
    if choice in {"okay", "good", "remembered"}:
        return min(60, max(2, current * 2 if current else 3))
    if choice in {"easy", "mastered"}:
        return min(90, max(4, current * 3 if current else 7))
    raise ValueError("Choose Hard, Okay, or Easy.")


def due_reviews(chapters: Iterable[dict[str, Any]], on_day: date | None = None) -> list[dict[str, Any]]:
    """Return incomplete topics due for review, keeping malformed records out."""
    today = on_day or date.today()
    due: list[dict[str, Any]] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            continue
        try:
            review_day = date.fromisoformat(str(chapter.get("next_review", "")))
        except (TypeError, ValueError):
            continue
        if review_day <= today:
            due.append(chapter)
    return sorted(due, key=lambda item: (str(item.get("next_review", "")),
                                         str(item.get("subject", "")).casefold(),
                                         str(item.get("title", "")).casefold()))


def deadline_risk(task: dict[str, Any], today: date | None = None) -> tuple[str, int]:
    """Give a transparent deadline risk label and numeric score (0–100)."""
    if task.get("status") == "Done" or task.get("archived"):
        return "done", 0
    due = task.get("due")
    if not due:
        return "no deadline", 0
    try:
        days = (date.fromisoformat(str(due)) - (today or date.today())).days
    except (TypeError, ValueError):
        return "check date", 0
    priority = {"high": 25, "normal": 12, "low": 0}.get(str(task.get("priority", "normal")).casefold(), 0)
    effort = max(0, min(600, int(task.get("estimate_minutes", 0) or 0)))
    score = min(100, priority + (60 if days < 0 else 45 if days == 0 else 30 if days == 1 else 18 if days <= 3 else 0)
                + (20 if effort >= 180 else 10 if effort >= 90 else 0))
    label = "high risk" if score >= 65 else "watch" if score >= 35 else "on track"
    return label, score


def workload_by_day(tasks: Iterable[dict[str, Any]], start: date | None = None, days: int = 7) -> list[dict[str, Any]]:
    """Sum estimated minutes for open tasks across the next N due dates."""
    first = start or date.today()
    count = max(1, min(90, int(days)))
    results = [{"date": (first + timedelta(days=offset)).isoformat(), "minutes": 0, "tasks": 0}
               for offset in range(count)]
    index = {row["date"]: row for row in results}
    for task in tasks:
        if not isinstance(task, dict) or task.get("status") == "Done" or task.get("archived"):
            continue
        row = index.get(str(task.get("due", "")))
        if row is None:
            continue
        try:
            effort = max(0, min(600, int(task.get("estimate_minutes", 0) or 0)))
        except (TypeError, ValueError, OverflowError):
            effort = 0
        row["minutes"] += effort
        row["tasks"] += 1
    return results


def would_create_dependency_cycle(tasks: Iterable[dict[str, Any]], task_id: str,
                                  dependencies: Iterable[str]) -> bool:
    """Check that a task cannot depend on itself through a chain of task links."""
    graph = {str(row.get("id")): [str(value) for value in row.get("depends_on", [])]
             for row in tasks if isinstance(row, dict) and row.get("id")}
    graph[str(task_id)] = [str(value) for value in dependencies]
    pending = list(graph[str(task_id)])
    visited = set()
    while pending:
        current = pending.pop()
        if current == str(task_id):
            return True
        if current in visited:
            continue
        visited.add(current)
        pending.extend(graph.get(current, []))
    return False


def blocking_dependencies(tasks: Iterable[dict[str, Any]], task: dict[str, Any]) -> list[str]:
    """Return titles of unfinished tasks that block the selected task."""
    by_id = {str(row.get("id")): row for row in tasks if isinstance(row, dict) and row.get("id")}
    blocked = []
    for dependency in task.get("depends_on", []):
        row = by_id.get(str(dependency))
        if row is not None and row.get("status") != "Done" and not row.get("archived"):
            blocked.append(str(row.get("title", "Untitled")))
    return blocked


def schedule_conflicts(items: Iterable[dict[str, Any]]) -> list[tuple[str, str]]:
    """Find overlaps in explicit timed task blocks; entries without valid times are ignored."""
    parsed = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            day = date.fromisoformat(str(item.get("date", "")))
            start = datetime.strptime(str(item.get("start", "")), "%H:%M")
            duration = max(1, min(1440, int(item.get("duration_minutes", 0))))
        except (TypeError, ValueError, OverflowError):
            continue
        begin = day.toordinal() * 1440 + start.hour * 60 + start.minute
        parsed.append((begin, begin + duration, str(item.get("title", "Untitled"))[:100]))
    parsed.sort()
    conflicts = []
    furthest_end = -1
    previous = ""
    for begin, end, title in parsed:
        if begin < furthest_end:
            conflicts.append((previous, title))
        if end > furthest_end:
            furthest_end, previous = end, title
    return conflicts


def goal_projection(target: int, current: int, recent_daily_average: float) -> int | None:
    """Return days to a numeric goal, or None when the recent trend cannot reach it."""
    target, current = max(0, int(target)), max(0, int(current))
    if current >= target:
        return 0
    if recent_daily_average <= 0:
        return None
    return max(1, int((target - current + recent_daily_average - 1) // recent_daily_average))


def completion_rate(tasks: Iterable[dict[str, Any]], since: date | None = None) -> tuple[int, int, float]:
    """Count tasks completed on or before their due date and return the rate."""
    rows = [task for task in tasks if isinstance(task, dict) and task.get("completed_at")]
    if since:
        rows = [task for task in rows if str(task.get("completed_at", ""))[:10] >= since.isoformat()]
    eligible = [task for task in rows if task.get("due")]
    on_time = 0
    for task in eligible:
        try:
            on_time += date.fromisoformat(str(task["completed_at"])[:10]) <= date.fromisoformat(str(task["due"]))
        except (TypeError, ValueError):
            continue
    return on_time, len(eligible), (100.0 * on_time / len(eligible)) if eligible else 0.0


def priority_matrix(tasks: Iterable[dict[str, Any]], today: date | None = None) -> dict[str, list[dict[str, Any]]]:
    """Group open tasks by due-date urgency and task importance without changing them."""
    today = today or date.today()
    groups: dict[str, list[dict[str, Any]]] = {
        "Urgent and important": [], "Urgent": [], "Important": [], "Later": []
    }
    for task in tasks:
        if not isinstance(task, dict) or task.get("archived") or task.get("status") == "Done":
            continue
        try:
            days_left = (date.fromisoformat(str(task.get("due", ""))) - today).days
            urgent = days_left <= 2
        except (TypeError, ValueError):
            urgent = False
        important = (str(task.get("priority", "")).casefold() == "high" or
                     str(task.get("subject", "")).casefold() in {"exam", "test"})
        key = ("Urgent and important" if urgent and important else
               "Urgent" if urgent else "Important" if important else "Later")
        groups[key].append(task)
    for group in groups.values():
        group.sort(key=lambda task: (str(task.get("due") or "9999"), str(task.get("title", "")).casefold()))
    return groups


def _ics_escape(value: Any) -> str:
    return str(value or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def export_ics(events: Iterable[dict[str, Any]]) -> str:
    """Export saved events to a dependency-free, UTF-8 iCalendar document."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DailyFit//Offline Calendar//EN", "CALSCALE:GREGORIAN"]
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            continue
        try:
            day = date.fromisoformat(str(event.get("date", "")))
        except ValueError:
            continue
        uid = re.sub(r"[^A-Za-z0-9_.@-]", "", str(event.get("id") or f"dailyfit-{index}")) or f"dailyfit-{index}"
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@dailyfit.local", f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"])
        if event.get("all_day") or not event.get("time"):
            lines.append(f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}")
        else:
            try:
                start = datetime.combine(day, time.fromisoformat(str(event["time"])))
            except (TypeError, ValueError):
                continue
            lines.append(f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}")
        lines.append(f"SUMMARY:{_ics_escape(event.get('title', 'Untitled'))}")
        if event.get("description"):
            lines.append(f"DESCRIPTION:{_ics_escape(event['description'])}")
        if event.get("category"):
            lines.append(f"CATEGORIES:{_ics_escape(event['category'])}")
        if event.get("repeat") in {"Daily", "Weekly", "Monthly", "Yearly"}:
            lines.append(f"RRULE:FREQ={str(event['repeat']).upper()}")
        exceptions = [str(value) for value in event.get("exceptions", []) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value))]
        if exceptions:
            lines.append("EXDATE;VALUE=DATE:" + ",".join(value.replace("-", "") for value in exceptions))
        if event.get("color"):
            lines.append(f"X-DAILYFIT-COLOR:{_ics_escape(event['color'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def import_ics(content: str) -> list[dict[str, Any]]:
    """Read basic VEVENT records without following links or contacting a server."""
    if not isinstance(content, str) or len(content.encode("utf-8")) > 2_000_000:
        raise ValueError("Calendar file is too large or is not text.")
    logical = []
    for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")) and logical:
            logical[-1] += line[1:]
        else:
            logical.append(line)
    events: list[dict[str, Any]] = []
    current: dict[str, str] | None = None
    for line in logical:
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT":
            if current is not None:
                raw_start = current.get("DTSTART", "")
                try:
                    if len(raw_start) == 8:
                        event_day = datetime.strptime(raw_start, "%Y%m%d").date()
                        event_time, all_day = "", True
                    else:
                        is_utc = raw_start.endswith("Z")
                        value = raw_start.rstrip("Z")
                        fmt = "%Y%m%dT%H%M%S" if len(value) >= 15 else "%Y%m%dT%H%M"
                        parsed = datetime.strptime(value, fmt)
                        if is_utc:
                            parsed = parsed.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
                        event_day, event_time, all_day = parsed.date(), parsed.strftime("%H:%M"), False
                    title = current.get("SUMMARY", "Untitled")[:160] or "Untitled"
                    repeat = current.get("RRULE", "").upper()
                    repeat_map = {"FREQ=DAILY": "Daily", "FREQ=WEEKLY": "Weekly",
                                  "FREQ=MONTHLY": "Monthly", "FREQ=YEARLY": "Yearly"}
                    exceptions = []
                    for raw_day in current.get("EXDATE", "").split(","):
                        try:
                            exceptions.append(datetime.strptime(raw_day.strip()[:8], "%Y%m%d").date().isoformat())
                        except ValueError:
                            continue
                    events.append({"id": f"ics-{len(events)}-{event_day.isoformat()}", "title": title,
                                   "date": event_day.isoformat(), "time": event_time, "all_day": all_day,
                                   "description": current.get("DESCRIPTION", "")[:2000],
                                   "repeat": repeat_map.get(repeat, "Never"),
                                   "category": current.get("CATEGORIES", "")[:80], "exceptions": exceptions,
                                   "color": current.get("X-DAILYFIT-COLOR", "")})
                except (ValueError, OverflowError):
                    pass
            current = None
            continue
        if current is None or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.split(";", 1)[0].upper()
        if key in {"DTSTART", "SUMMARY", "DESCRIPTION", "RRULE", "EXDATE", "CATEGORIES", "X-DAILYFIT-COLOR"}:
            current[key] = value.replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
    return events


def csv_flashcards(records: Iterable[dict[str, Any]]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=("subject", "question", "answer", "difficulty"))
    writer.writeheader()
    for item in records:
        if isinstance(item, dict):
            writer.writerow({key: str(item.get(key, "")) for key in writer.fieldnames})
    return stream.getvalue()


def parse_flashcards_csv(content: str) -> list[dict[str, str]]:
    if len(content.encode("utf-8")) > 1_000_000:
        raise ValueError("Flashcard file is too large.")
    reader = csv.DictReader(io.StringIO(content))
    if not {"question", "answer"}.issubset(set(reader.fieldnames or [])):
        raise ValueError("CSV needs question and answer columns.")
    cards = []
    for row in reader:
        question, answer = str(row.get("question") or "").strip(), str(row.get("answer") or "").strip()
        if question and answer:
            cards.append({"subject": str(row.get("subject") or "General").strip()[:40],
                          "question": question[:500], "answer": answer[:2000],
                          "difficulty": str(row.get("difficulty") or "").strip()[:30]})
        if len(cards) > 1000:
            raise ValueError("A flashcard import can contain at most 1,000 cards.")
    return cards


def task_csv(tasks: Iterable[dict[str, Any]]) -> str:
    stream = io.StringIO(newline="")
    fields = ("title", "due", "subject", "priority", "status", "estimate_minutes", "project", "tags")
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for task in tasks:
        if isinstance(task, dict):
            writer.writerow({key: str(task.get(key, "")) for key in fields})
    return stream.getvalue()


def parse_task_csv(content: str) -> list[dict[str, Any]]:
    if len(content.encode("utf-8")) > 1_000_000:
        raise ValueError("Task file is too large.")
    reader = csv.DictReader(io.StringIO(content))
    if not {"title", "due"}.issubset(set(reader.fieldnames or [])):
        raise ValueError("CSV needs title and due columns.")
    tasks = []
    for row in reader:
        title = str(row.get("title") or "").strip()
        due = str(row.get("due") or "").strip()
        if due:
            date.fromisoformat(due)
        if not title:
            continue
        try:
            estimate = max(0, min(600, int(row.get("estimate_minutes") or 0)))
        except (ValueError, TypeError, OverflowError):
            estimate = 0
        tasks.append({"id": f"import-{len(tasks)}-{datetime.now().timestamp():.0f}",
                      "title": title[:140], "due": due,
                      "subject": str(row.get("subject") or "General").strip()[:40],
                      "priority": str(row.get("priority") or "Normal").title(),
                      "status": "Pending", "estimate_minutes": estimate,
                      "created_at": datetime.now().isoformat(timespec="seconds"),
                      "project": str(row.get("project") or "").strip()[:80],
                      "tags": str(row.get("tags") or "").strip()[:200],
                      "subtasks": [], "repeat": "Never", "repeat_spawned": False})
        if len(tasks) > 2000:
            raise ValueError("A task import can contain at most 2,000 tasks.")
    return tasks


def printable_html(title: str, rows: Iterable[tuple[str, str]]) -> str:
    """Render simple, escaped, print-ready local data."""
    body = "\n".join(f"<tr><th>{escape(str(left))}</th><td>{escape(str(right))}</td></tr>" for left, right in rows)
    return ("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><title>" + escape(title) +
            "</title><style>body{font:16px Segoe UI,Arial;max-width:900px;margin:2rem auto;padding:0 1rem}"
            "table{border-collapse:collapse;width:100%}th,td{border:1px solid #888;padding:.5rem;text-align:left}"
            "@media print{body{margin:0}}</style><h1>" + escape(title) + "</h1><table>" + body +
            "</table></html>")


def parse_closure_csv(content: str) -> list[str]:
    """Read school-closure dates from a one-column CSV or a CSV date column."""
    if len(content.encode("utf-8")) > 500_000:
        raise ValueError("Closure file is too large.")
    rows = list(csv.reader(io.StringIO(content)))
    if not rows:
        return []
    header = [str(value).strip().casefold() for value in rows[0]]
    date_index = next((index for index, name in enumerate(header) if name in {"date", "day", "closure_date"}), None)
    start = 1 if date_index is not None else 0
    date_index = 0 if date_index is None else date_index
    dates = []
    for row in rows[start:]:
        if date_index >= len(row) or not row[date_index].strip():
            continue
        value = date.fromisoformat(row[date_index].strip()).isoformat()
        if value not in dates:
            dates.append(value)
        if len(dates) > 1000:
            raise ValueError("A closure import can contain at most 1,000 dates.")
    return dates


def word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", str(text), flags=re.UNICODE))
