"""Pure helpers for DailyFit's offline study tracker."""
from __future__ import annotations

from datetime import date, timedelta
import math
from typing import Any


def parse_mark(score: str, maximum: str) -> tuple[float, float]:
    """Validate an exam mark while allowing decimals such as 17.5/20."""
    earned = float(score.strip())
    total = float(maximum.strip())
    if not math.isfinite(earned) or not math.isfinite(total) or total <= 0 or earned < 0 or earned > total:
        raise ValueError("Marks must be between zero and the maximum score.")
    return earned, total


def chapter_progress(chapters: list[dict[str, Any]], subject: str | None = None) -> tuple[int, int]:
    items = [item for item in chapters if not subject or item.get("subject") == subject]
    return sum(bool(item.get("done")) for item in items), len(items)


def study_totals(sessions: dict[str, list[dict[str, Any]]], today: date | None = None) -> dict[str, int]:
    today = today or date.today()
    week_start = today - timedelta(days=6)
    month_start = today.replace(day=1)
    totals = {"today": 0, "week": 0, "month": 0}
    for raw_day, entries in sessions.items():
        try:
            session_day = date.fromisoformat(raw_day)
        except (TypeError, ValueError):
            continue
        if not isinstance(entries, list):
            continue
        minutes = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                minutes += max(0, int(entry.get("minutes", 0)))
            except (TypeError, ValueError, OverflowError):
                continue
        if session_day == today:
            totals["today"] += minutes
        if week_start <= session_day <= today:
            totals["week"] += minutes
        if month_start <= session_day <= today:
            totals["month"] += minutes
    return totals


def subject_totals(sessions: dict[str, list[dict[str, Any]]], start: date | None = None,
                   end: date | None = None) -> dict[str, int]:
    totals: dict[str, int] = {}
    for raw_day, entries in sessions.items():
        if start or end:
            try:
                session_day = date.fromisoformat(raw_day)
            except (TypeError, ValueError):
                continue
            if start and session_day < start or end and session_day > end:
                continue
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            subject = str(entry.get("subject") or "Unassigned").strip()[:40] or "Unassigned"
            try:
                minutes = max(0, int(entry.get("minutes", 0)))
            except (TypeError, ValueError, OverflowError):
                continue
            totals[subject] = totals.get(subject, 0) + minutes
    return totals
