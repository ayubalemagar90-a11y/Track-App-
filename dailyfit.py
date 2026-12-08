"""
DailyFit — lightweight Windows personal routine tracker.
Uses only Python's standard library plus optional winotify for Windows toast alerts.
"""
from __future__ import annotations

import hashlib
import csv
import copy
import ctypes
import importlib.util
import json
import traceback
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog, colorchooser
from dailyfit_storage import (SCHEMA_VERSION, atomic_copy_file, atomic_save_json, inspect_data_integrity,
                              load_json_with_recovery, merge_and_validate, prune_daily_backups)
from dailyfit_study import chapter_progress, parse_mark, study_totals, subject_totals
from dailyfit_advanced import (blocking_dependencies, completion_rate, csv_flashcards,
                               deadline_risk, due_reviews, exam_countdown,
                               format_exam_time_12h, parse_exam_time_12h,
                               export_ics, import_ics, parse_closure_csv, parse_flashcards_csv, parse_task_csv,
                               printable_html, priority_matrix, review_interval, schedule_conflicts, task_csv, word_count,
                               workload_by_day, would_create_dependency_cycle)

try:
    from nepdate import NepaliDate
    from nepdate_patro import info as patro_info
except ImportError:
    NepaliDate = patro_info = None

try:
    from version_info import APP_VERSION
except Exception:
    APP_VERSION = "0.5.1"

APP_NAME = "DailyFit"
NEPALI_MONTHS_EN = {
    1: "Baisakh", 2: "Jestha", 3: "Asar", 4: "Shrawan", 5: "Bhadra",
    6: "Ashwin", 7: "Kartik", 8: "Mangsir", 9: "Poush", 10: "Magh",
    11: "Falgun", 12: "Chaitra",
}
NEPALI_MONTHS_NE = {
    1: "बैशाख", 2: "जेठ", 3: "असार", 4: "साउन", 5: "भदौ",
    6: "असोज", 7: "कार्तिक", 8: "मंसिर", 9: "पुष", 10: "माघ",
    11: "फागुन", 12: "चैत",
}
NEPALI_MONTHS = NEPALI_MONTHS_NE
WEEKDAYS_EN = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
WEEKDAYS_NE = ["आइत", "सोम", "मंगल", "बुध", "बिही", "शुक्र", "शनि"]

def local_calendar_month(year, month):
    """Build one BS month from the bundled, free NepDate data; no calendar API is used."""
    if NepaliDate is None or patro_info is None:
        return None
    first = NepaliDate(int(year), int(month), 1)
    ad_day = first.to_date()
    last = first.last_of_month().to_date()
    days = []
    while ad_day <= last:
        bs_day = NepaliDate.from_date(ad_day)
        bs_key = (bs_day.year, bs_day.month, bs_day.day)
        # Date conversion covers more years than the bundled Patro event data.
        has_patro_data = (2077, 1, 1) <= bs_key <= (2084, 8, 20)
        day_info = patro_info(bs_day) if has_patro_data else None
        events = [{
            "name": event.en, "name_np": event.np,
            "text": {"en": event.en, "ne": event.np},
            "holiday": "national" if day_info.is_public_holiday else None,
        } for event in (day_info.events if day_info else [])]
        tithi = day_info.tithi if day_info else None
        bs_ne = f"{bs_day.day} {NEPALI_MONTHS_NE[bs_day.month]} {bs_day.year}, {WEEKDAYS_NE[(ad_day.weekday()+1)%7]}बार"
        bs_en = f"{bs_day.day} {NEPALI_MONTHS_EN[bs_day.month]} {bs_day.year}, {ad_day.strftime('%A')}"
        days.append({
            "ad": ad_day.isoformat(),
            "bs": {"year": bs_day.year, "month": bs_day.month, "day": bs_day.day},
            "weekday": (ad_day.weekday() + 1) % 7,
            "holiday": bool(day_info and day_info.is_public_holiday),
            "events": events,
            "text": {
                "bs": {"ne": bs_ne, "en": bs_en},
                "tithi": {"ne": tithi.np if tithi else "", "en": tithi.en if tithi else ""},
            },
        })
        ad_day += timedelta(days=1)
    return {"year": int(year), "month": int(month), "days": days}


def next_poush_six(today=None):
    """Return the next Poush 6 in Bikram Sambat and Gregorian calendars."""
    if NepaliDate is None:
        return None
    current = today or date.today()
    try:
        bs_today = NepaliDate.from_date(current)
        bs_year = int(bs_today.year)
        target = NepaliDate(bs_year, 9, 6).to_date()
        if target < current:
            bs_year += 1
            target = NepaliDate(bs_year, 9, 6).to_date()
        return bs_year, target
    except (TypeError, ValueError, OverflowError):
        return None


def default_exam_countdowns():
    """Seed the requested Second Terminal countdown on the next Poush 6."""
    upcoming = next_poush_six()
    if not upcoming:
        return []
    bs_year, target = upcoming
    return [{
        "id": f"second-terminal-poush-6-{bs_year}",
        "title": "Second Terminal",
        "date": target.isoformat(),
        "exam_time": "",
        "created_at": "",
    }]


def exam_date_label(date_text):
    """Display a saved Gregorian exam date as its Bikram Sambat date when possible."""
    try:
        exam_day = date.fromisoformat(str(date_text))
    except (TypeError, ValueError):
        return str(date_text or "")
    if NepaliDate is None:
        return exam_day.isoformat()
    try:
        bs = NepaliDate.from_date(exam_day)
        return f"{bs.day} {NEPALI_MONTHS_EN.get(bs.month, '')} {bs.year}"
    except (TypeError, ValueError, OverflowError):
        return exam_day.isoformat()
USER_HOME = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
APP_DIR = USER_HOME / "DailyFit"
APP_DIR.mkdir(parents=True, exist_ok=True)
DATA_FILE = APP_DIR / "data.json"
BACKUP_DIR = APP_DIR / "backups"

THEMES = {
    "Purple": {"bg": "#101722", "panel": "#1b2637", "panel2": "#243249",
               "fg": "#f2f5fa", "muted": "#aab6c7", "accent": "#a78bfa",
               "border": "#34445c"},
    "Ocean": {"bg": "#0e2029", "panel": "#1b3540", "panel2": "#244653",
              "fg": "#f1f7f8", "muted": "#a9c0c7", "accent": "#5ed1e6",
              "border": "#345763"},
    "Light": {"bg": "#f2f5fb", "panel": "#ffffff", "panel2": "#e8edf7",
              "fg": "#172033", "muted": "#657188", "accent": "#6653dd",
              "border": "#d5ddeb"},
}

UI_NE = {
    "Dashboard": "ड्यासबोर्ड", "Timetable": "समयतालिका", "Tasks": "कार्यहरू",
    "Habits": "बानीहरू", "History": "इतिहास", "Trainer": "अभ्यास",
    "Calendar": "पात्रो", "Notes": "टिपोट", "Settings": "सेटिङ",
    "Personal routine & wellness": "दैनिक तालिका र स्वास्थ्य",
    "Open the Dashboard page": "ड्यासबोर्ड खोल्नुहोस्",
    "Open the Timetable page": "समयतालिका खोल्नुहोस्",
    "Open the Tasks page": "कार्यहरू खोल्नुहोस्",
    "Open the Habits page": "बानीहरू खोल्नुहोस्",
    "Open the History page": "इतिहास खोल्नुहोस्",
    "Open the Trainer page": "अभ्यास खोल्नुहोस्",
    "Open the Calendar page": "पात्रो खोल्नुहोस्",
    "Open the Notes page": "टिपोट खोल्नुहोस्",
    "Open the Settings page": "सेटिङ खोल्नुहोस्",
    "DAILY COUNTERS": "दैनिक गणना", "TODAY'S TIMETABLE": "आजको समयतालिका",
    "NOW AND NEXT PERIOD": "अहिले र अर्को कक्षा", "CURRENT PERIOD": "अहिलेको कक्षा",
    "NEXT PERIOD": "अर्को कक्षा", "NEPALI PATRO": "नेपाली पात्रो",
    "APPEARANCE": "रूपरङ", "CALENDAR AND CLOCK": "पात्रो र समय",
    "QUIET HOURS": "शान्त समय", "TIMETABLE REMINDERS": "समयतालिका सूचना",
    "AUTOMATIC UPDATES": "स्वचालित अपडेट", "WINDOWS STARTUP": "विन्डोज सुरु हुँदा",
    "PRIVATE DATA BACKUP": "निजी डाटा ब्याकअप",
    "Save preferences": "सेटिङ सुरक्षित गर्नुहोस्", "Save quiet hours": "शान्त समय सुरक्षित गर्नुहोस्",
    "Check for updates now": "अपडेट जाँच गर्नुहोस्", "Export backup…": "ब्याकअप निकाल्नुहोस्…",
    "Restore backup…": "ब्याकअप पुनर्स्थापना…", "Enable Windows startup": "विन्डोजसँगै सुरु गर्नुहोस्",
    "Disable Windows startup": "विन्डोजसँगै सुरु बन्द गर्नुहोस्",
    "Exit DailyFit completely": "DailyFit पूर्ण रूपमा बन्द गर्नुहोस्",
    "Add counter history": "गणना इतिहास थप्नुहोस्", "Today": "आज",
    "Show date": "मिति देखाउनुहोस्", "Next day ▶": "अर्को दिन ▶",
    "◀ Previous day": "◀ अघिल्लो दिन", "Selected day": "छानिएको दिन",
    "All time": "सबै समय", "Settings": "सेटिङ",
    "App language": "अनुप्रयोग भाषा", "Dates": "मिति", "Layout": "ढाँचा",
    "Text": "अक्षर", "Open this page at launch": "खुल्दा यो पृष्ठ खोल्नुहोस्",
    "High contrast": "उच्च कन्ट्रास्ट", "Choose accent color…": "रङ छान्नुहोस्…",
    "Save appearance": "रूप सुरक्षित गर्नुहोस्", "Dashboard cards (select, then move up/down)": "ड्यासबोर्ड कार्ड (छानेर माथि/तल सार्नुहोस्)",
    "Counters": "गणना", "Timetable": "समयतालिका", "Current / next": "अहिले / अर्को", "Nepali Patro": "नेपाली पात्रो",
    "Move up": "माथि सार्नुहोस्", "Move down": "तल सार्नुहोस्", "Save dashboard cards": "ड्यासबोर्ड कार्ड सुरक्षित गर्नुहोस्",
    "Water glass size (mL)": "पानीको गिलास (mL)", "Save glass size": "गिलासको मात्रा सुरक्षित गर्नुहोस्",
    "Set counter goal": "गणना लक्ष्य राख्नुहोस्", "Undo last counter change": "अघिल्लो गणना सच्याउनुहोस्",
    "+ Add my own counter": "+ आफ्नै गणना थप्नुहोस्", "Export counter CSV…": "गणना CSV निकाल्नुहोस्…",
    "COUNTER TRENDS": "गणनाको प्रगति", "Ready alert lead time (minutes)": "तयारी सूचनाको समय (मिनेट)",
    "Save alert settings": "सूचना सेटिङ सुरक्षित गर्नुहोस्", "Preview": "पूर्वावलोकन",
    "Choose WAV…": "WAV छान्नुहोस्…", "Import…": "आयात…", "Export…": "निर्यात…",
    "Color / tags / alert…": "रङ / ट्याग / सूचना…", "Weekday-specific school plan": "बारअनुसारको विद्यालय योजना",
    "Load weekday plan": "बारको योजना खोल्नुहोस्", "Save as weekday plan": "बारको योजना सुरक्षित गर्नुहोस्",
    "Use shared plan": "साझा योजना प्रयोग गर्नुहोस्", "Move line ↑": "लाइन माथि सार्नुहोस् ↑",
    "Move line ↓": "लाइन तल सार्नुहोस् ↓", "Add from template…": "ढाँचाबाट थप्नुहोस्…",
    "Export note…": "टिपोट निर्यात गर्नुहोस्…", "Start / reset rest timer": "आराम टाइमर सुरु / फेरि राख्नुहोस्",
    "Rest minutes": "आराम (मिनेट)", "Save preferences": "प्राथमिकता सुरक्षित गर्नुहोस्",
    "Choose a plan": "योजना छान्नुहोस्", "Search": "खोज्नुहोस्", "Today": "आज",
}

DEFAULTS = {
    "theme": "Purple",
    "accent_color": "",
    "high_contrast": False,
    "ui_density": "Comfortable",
    "font_scale": 1.0,
    "app_language": "en",
    "calendar_date_mode": "Both",
    "start_page": "Dashboard",
    "dashboard_widgets": {"live_clock": True, "counters": True, "timetable": True, "periods": True, "nepali": True, "exams": True},
    "dashboard_order": ["live_clock", "counters", "timetable", "periods", "exams", "nepali"],
    "sidebar_collapsed": False,
    "page_shortcuts": {str(i): page for i, page in enumerate(
        ("Dashboard", "Timetable", "Tasks", "Study", "Habits", "History", "Trainer", "Calendar", "Notes"), 1)},
    "compact_widget_geometry": "",
    "weekday_schedule": [
        "05:45 | Wake up and get ready",
        "06:00 | Morning study",
        "07:00 | Breakfast and prepare for school",
        "09:00 | School",
        "16:30 | Return home, snack and rest",
        "17:30 | Homework and study",
        "19:00 | Dinner",
        "19:30 | Revision / reading",
        "20:45 | Free time and prepare for tomorrow",
        "21:30 | Sleep",
    ],
    "home_schedule": [
        "07:00 | Wake up and breakfast",
        "08:00 | Study session",
        "09:00 | Short break",
        "09:30 | Homework / reading",
        "11:00 | Free time or help at home",
        "12:30 | Lunch and rest",
        "14:00 | Study session",
        "15:00 | Hobby / relaxing break",
        "17:00 | Review and personal tasks",
        "19:00 | Dinner",
        "20:00 | Relax and prepare for tomorrow",
        "21:30 | Sleep",
    ],
    "weekend_schedule": [
        "07:30 | Wake up and breakfast",
        "08:30 | Study / catch up",
        "10:00 | Free time",
        "11:00 | Hobby or family time",
        "12:30 | Lunch",
        "14:00 | Relax / reading",
        "17:00 | Personal projects",
        "19:00 | Dinner",
        "20:00 | Prepare for the week",
        "21:30 | Sleep",
    ],
    "holiday_schedule": [
        "07:30 | Wake up and breakfast",
        "08:30 | Relaxed study or reading",
        "10:00 | Family / free time",
        "12:30 | Lunch",
        "14:00 | Hobby time",
        "18:00 | Free time",
        "19:00 | Dinner",
        "20:00 | Relax",
        "21:30 | Sleep",
    ],
    "notes": "",
    "activities": ["Water (mL)"],
    "counter_meta": {"Water (mL)": {"unit": "mL", "icon": "💧"}},
    "counter_goals": {},
    "counter_history": [],
    "water_step": 300,
    "water_goal_ml": 0,
    "counts": {},
    "day_modes": {},
    "school_closures": [],
    "reminders_enabled": True,
    "period_alert_minutes": 5,
    "period_voice_enabled": True,
    "period_sound_enabled": True,
    "period_voice_rate": 0,
    "period_voice_volume": 100,
    "period_sound_path": "",
    "schedule_alerts": {},
    "schedule_item_meta": {},
    "weekday_schedule_overrides": {},
    "startup_enabled": False,
    "github_repo": "ayubalemagar90-a11y/Track-App-",
    "calendar_language": "ne",
    "calendar_view_mode": "month",
    "week_starts_monday": False,
    "time_format": "12h",
    "tasks": [],
    "study_subjects": [],
    "study_chapters": [],
    "flashcards": [],
    "study_resources": [],
    "study_weekly_goals": {},
    "exam_results": [],
    "exam_countdowns": default_exam_countdowns(),
    "task_templates": [
        {"title": "Study one topic", "subject": "Study", "priority": "Normal"},
        {"title": "Review class notes", "subject": "Study", "priority": "Normal"},
        {"title": "Prepare school bag", "subject": "Personal", "priority": "Low"},
        {"title": "Practice exam questions", "subject": "Exam", "priority": "High"},
    ],
    "habits": [],
    "habit_logs": {},
    "calendar_events": [],
    "calendar_categories": ["School", "Personal", "Other"],
    "notes_entries": [],
    "daily_goals": [],
    "weekly_goals": [],
    "mood_logs": {},
    "reflections": {},
    "sleep_logs": {},
    "quiet_hours": {"enabled": False, "start": "21:00", "end": "07:00"},
    "wellness_enabled": True,
    "exercise_goal": 3,
    "exercise_sessions": [],
    "exercise_reminder_enabled": False,
    "exercise_reminder_time": "17:00",
    "focus_sessions": {},
    "focus_break_enabled": False,
    "focus_break_length": 5,
    "focus_sound_enabled": True,
    "focus_length": 25,
    "rest_length": 1,
    "water_reminders_enabled": False,
    "break_reminders_enabled": False,
    "last_wellness_reminder": "",
    "backup_dir": "",
    "backup_retention_count": 0,
    "statistics_enabled": True,
    "daily_study_limit_minutes": 0,
    "daily_task_capacity_minutes": 0,
    "task_views": [],
    "task_categories": ["General", "Study", "Exam", "Test", "Personal"],
    "habit_goals": {},
    "habit_reminders": {},
    "habit_notes": {},
    "calendar_term_start": "",
    "calendar_term_end": "",
    "update_checks_enabled": False,
    "update_channel": "stable",
    "update_history": [],
    "reminder_snoozes": {},
    "reminder_history": [],
    "window_geometry": "",
    "setup_complete": False,
    "data_schema_version": SCHEMA_VERSION,
}

DATA_SECTION_LABELS = {
    "weekday_schedule": "School-day timetable", "home_schedule": "Home-day timetable",
    "weekend_schedule": "Weekend timetable", "holiday_schedule": "Holiday timetable",
    "weekday_schedule_overrides": "Weekday timetable changes", "activities": "Counter names",
    "counter_meta": "Counter details", "counter_goals": "Counter goals", "counts": "Counter history",
    "counter_history": "Counter change log", "tasks": "Tasks", "task_templates": "Task templates",
    "study_subjects": "Study subjects", "study_chapters": "Chapters and review dates",
    "flashcards": "Flashcards", "study_resources": "Local study resources",
    "exam_results": "Exam marks", "exam_countdowns": "Exam countdowns",
    "focus_sessions": "Study sessions", "habits": "Habits",
    "habit_logs": "Habit history", "calendar_events": "Calendar events", "school_closures": "School closures",
    "notes_entries": "Notes", "daily_goals": "Daily goals", "weekly_goals": "Weekly goals",
    "mood_logs": "Mood check-ins", "reflections": "Reflections", "sleep_logs": "Sleep notes",
}

DATA_LOAD_NOTICE = ""

def load_data():
    old_file = Path.home() / "DailyFitPlanner" / "planner.json"
    merged, notice = load_json_with_recovery(DATA_FILE, BACKUP_DIR, DEFAULTS, old_file)
    global DATA_LOAD_NOTICE
    DATA_LOAD_NOTICE = notice
    if merged.get("notes") and not merged.get("notes_entries"):
        merged["notes_entries"] = [{
            "id": str(int(time.time())), "title": "My notes", "category": "General",
            "tags": "", "body": merged["notes"], "pinned": True,
            "created": date.today().isoformat(),
        }]
    if not merged.get("github_repo"):
        merged["github_repo"] = DEFAULTS["github_repo"]
    return merged

DATA = load_data()

def save_data():
    atomic_save_json(DATA_FILE, DATA)

def validate_backup_data(raw):
    """Validate a backup and keep older standalone notes in the notes list."""
    merged = merge_and_validate(DEFAULTS, raw)
    if isinstance(raw, dict) and isinstance(raw.get("notes"), str) and raw.get("notes") and not merged.get("notes_entries"):
        merged["notes_entries"] = [{"id": f"legacy-{time.time_ns()}", "title": "My notes",
                                    "category": "General", "tags": "", "body": raw["notes"],
                                    "date": date.today().isoformat(), "pinned": True, "archived": False}]
    return merged

def parse_schedule(lines, include_duration=False):
    parsed = []
    occupied = set()
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) not in {2, 3}:
            raise ValueError(f"Use HH:MM | Activity | optional duration in minutes: {line}")
        clock, activity = parts[0], parts[1]
        datetime.strptime(clock.strip(), "%H:%M")
        activity = activity.strip()
        if not activity:
            raise ValueError("Activity names cannot be empty.")
        if clock in occupied:
            raise ValueError(f"Two activities cannot start at the same time: {clock}")
        occupied.add(clock)
        duration = None
        if len(parts) == 3 and parts[2]:
            try:
                duration = int(parts[2])
                if not 1 <= duration <= 720:
                    raise ValueError
            except ValueError:
                raise ValueError("Duration must be a whole number from 1 to 720 minutes.")
        parsed.append((clock, activity, duration))
    parsed.sort(key=lambda x: x[0])
    for current, following in zip(parsed, parsed[1:]):
        duration = current[2]
        if duration is not None:
            current_minutes = int(current[0][:2]) * 60 + int(current[0][3:])
            next_minutes = int(following[0][:2]) * 60 + int(following[0][3:])
            if current_minutes + duration > next_minutes:
                raise ValueError(f"'{current[1]}' overlaps the next activity at {following[0]}.")
    return parsed if include_duration else [(clock, activity) for clock, activity, _duration in parsed]

def day_key():
    return date.today().isoformat()

def date_is_weekend(day: date):
    return day.weekday() >= 5  # Saturday and Sunday

def version_tuple(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?", str(value).strip())
    if not match:
        raise ValueError("Version must use a three-part format such as 1.2.3.")
    return tuple(int(x) for x in match.groups())

def resource_path(name):
    """Return a bundled asset path in source runs and PyInstaller builds."""
    bundle_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return bundle_dir / name

class DailyFit(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"DailyFit  •  v{APP_VERSION}")
        try:
            app_icon = str(resource_path("DailyFit.ico"))
            self.iconbitmap(app_icon)
            self.iconbitmap(default=app_icon)
        except tk.TclError:
            pass
        self.geometry(DATA.get("window_geometry") or "1180x780")
        self.minsize(900, 620)
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.current_page = "Dashboard"
        self.sidebar_collapsed = bool(DATA.get("sidebar_collapsed", False))
        self.notes_dirty = False
        self.schedule_dirty = False
        self.tray_icon = None
        self.tray_ready = False
        self._closing_app = False
        self.dashboard_period_timer = None
        self.dashboard_live_timer = None
        self._wheel_remainder = 0.0
        self.safe_mode = "--safe-mode" in sys.argv
        self.current_schedule_type = "weekday_schedule"
        self.schedule_editor = None
        saved_calendar_month = DATA.get("calendar_view_bs", {})
        self.calendar_bs_year = saved_calendar_month.get("year")
        self.calendar_bs_month = saved_calendar_month.get("month")
        self.selected_calendar_ad = None
        self.month_days = []
        self.calendar_loading = False
        self.calendar_data_by_ad = {}
        self.calendar_view_mode = DATA.get("calendar_view_mode", "month")
        self.reminded = set()
        self.last_update_check = None
        self.update_timer_id = None
        self.focus_remaining = 0
        self.focus_running = False
        self.last_backup_date = ""
        self.theme = self.resolve_theme()
        try:
            scale = min(1.35, max(0.85, float(DATA.get("font_scale", 1.0))))
            self.tk.call("tk", "scaling", scale)
        except (tk.TclError, TypeError, ValueError):
            pass
        self._build_shell()
        start_page = DATA.get("start_page", "Dashboard")
        self.show_page(start_page if start_page in {"Dashboard", "Timetable", "Tasks", "Study", "Habits", "History", "Trainer", "Calendar", "Notes", "Settings"} else "Dashboard")
        if DATA_LOAD_NOTICE:
            self.after(900, lambda: messagebox.showwarning("DailyFit data update", DATA_LOAD_NOTICE, parent=self))
        if not self.safe_mode:
            self.after(100, self.start_tray_icon)
            self.after(5000, self.reminder_tick)
            if DATA.get("update_checks_enabled", True):
                self.after(12000, lambda: self.check_for_updates(silent=True, automatic=True))
        else:
            self.after(900, lambda: messagebox.showinfo(
                "Safe mode", "DailyFit opened in safe mode. Background reminders, tray startup, and update checks are paused for this run.", parent=self))
        if DATA.get("pending_release_notes"):
            self.after(1500, self.show_pending_release_notes)
        if (APP_DIR / "update_failure.txt").exists():
            self.after(1800, self.show_update_failure)
        self.after(2500, self.refresh_calendar_background)
        self.after(8000, self.automatic_backup)
        if not self.safe_mode and DATA.get("update_checks_enabled", True):
            self.update_timer_id = self.after(3600000, self.periodic_update_check)
        self.bind_all("<Alt-Left>", lambda _e: self.calendar_keyboard_move(-1), add="+")
        self.bind_all("<Alt-Right>", lambda _e: self.calendar_keyboard_move(1), add="+")
        self.bind_all("<Alt-Home>", lambda _e: self.calendar_today() if self.current_page == "Calendar" else None, add="+")
        self.bind_all("<Control-k>", lambda _e: self.open_quick_actions(), add="+")
        self.bind_all("<MouseWheel>", self.on_page_mousewheel, add="+")
        self.bind_all("<Button-4>", lambda event: self.on_page_mousewheel(event, 1), add="+")
        self.bind_all("<Button-5>", lambda event: self.on_page_mousewheel(event, -1), add="+")
        self.bind_all("<Prior>", self.on_page_scroll_key, add="+")
        self.bind_all("<Next>", self.on_page_scroll_key, add="+")
        self.bind_all("<Control-Home>", self.on_page_scroll_key, add="+")
        self.bind_all("<Control-End>", self.on_page_scroll_key, add="+")
        for shortcut_index in range(1, 10):
            self.bind_all(f"<Control-Key-{shortcut_index}>", self.handle_page_shortcut, add="+")
        if "--background" in sys.argv:
            self.after(700, self.hide_to_tray)

    def translate(self, text):
        if DATA.get("app_language", "en") == "ne":
            return UI_NE.get(str(text), str(text))
        return text

    def resolve_theme(self):
        choice = DATA.get("theme", "Purple")
        if choice == "Auto":
            choice = None
            if sys.platform == "win32":
                try:
                    import winreg
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                        choice = "Light" if winreg.QueryValueEx(key, "AppsUseLightTheme")[0] else "Purple"
                except (ImportError, OSError, FileNotFoundError):
                    choice = None
            if choice is None:
                choice = "Light" if 7 <= datetime.now().hour < 19 else "Purple"
        theme = dict(THEMES.get(choice, THEMES["Purple"]))
        custom_accent = DATA.get("accent_color", "")
        if isinstance(custom_accent, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", custom_accent):
            theme["accent"] = custom_accent
        if DATA.get("high_contrast"):
            theme.update(bg="#050505", panel="#101010", panel2="#202020", fg="#ffffff",
                         muted="#f0f0f0", border="#ffffff", accent="#ffe600")
        return theme

    def header_date_text(self):
        mode = DATA.get("calendar_date_mode", "Both")
        gregorian = date.today().strftime("%A, %d %B %Y")
        if mode == "AD" or NepaliDate is None:
            return gregorian
        bs = NepaliDate.from_date(date.today())
        month = NEPALI_MONTHS_NE.get(bs.month, "")
        bs_text = f"{bs.year} {month} {bs.day}"
        if DATA.get("app_language") == "ne":
            bs_text = f"{self.nepali_digits(bs.year)} {month} {self.nepali_digits(bs.day)}"
        return bs_text if mode == "BS" else f"{gregorian}  •  {bs_text}"

    def open_quick_actions(self):
        actions = {name.casefold(): name for name in
                   ("Dashboard", "Timetable", "History", "Tasks", "Study", "Habits", "Calendar", "Notes", "Settings",
                    "Search all records", "New task", "New note", "Add study subject")}
        choice = simpledialog.askstring(
            "DailyFit quick actions", "Type a page or action: " + ", ".join(actions.values()), parent=self
        )
        if choice:
            action = actions.get(choice.strip().casefold())
            if action in {"Dashboard", "Timetable", "History", "Tasks", "Study", "Habits", "Calendar", "Notes", "Settings"}:
                self.show_page(action)
            elif action == "Search all records":
                self.search_all_records()
            elif action == "New task":
                self.show_page("Tasks")
                self.after(100, self.add_task)
            elif action == "New note":
                self.show_page("Notes")
                self.after(100, self.new_note)
            elif action == "Add study subject":
                self.show_page("Study")
                self.after(100, lambda: self.study_subject_name_var.focus_set())
            else:
                messagebox.showinfo("Quick actions", "Type a page or action shown in the prompt.", parent=self)

    def search_all_records(self):
        query = simpledialog.askstring("Search DailyFit", "Search tasks, notes, events, chapters and exams:", parent=self)
        if not query or not query.strip():
            return
        needle = query.strip().casefold()
        records = []
        for item in DATA.get("tasks", []):
            if isinstance(item, dict) and needle in " ".join(str(item.get(key, "")) for key in ("title", "subject", "tags", "notes")).casefold():
                records.append(f"Task · {item.get('title', 'Untitled')}")
        for item in DATA.get("notes_entries", []):
            if isinstance(item, dict) and needle in " ".join(str(item.get(key, "")) for key in ("title", "category", "tags", "body")).casefold():
                records.append(f"Note · {item.get('title', 'Untitled note')}")
        for item in DATA.get("calendar_events", []):
            if isinstance(item, dict) and needle in " ".join(str(item.get(key, "")) for key in ("title", "description", "date", "tags")).casefold():
                records.append(f"Calendar · {item.get('title', 'Event')} ({item.get('date', '')})")
        for item in DATA.get("study_chapters", []):
            if isinstance(item, dict) and needle in f"{item.get('subject', '')} {item.get('title', '')}".casefold():
                records.append(f"Chapter · {item.get('subject', '')}: {item.get('title', '')}")
        for item in DATA.get("exam_results", []):
            if isinstance(item, dict) and needle in f"{item.get('subject', '')} {item.get('title', '')}".casefold():
                records.append(f"Exam · {item.get('subject', '')}: {item.get('title', '')}")
        body = "\n".join(records[:30]) if records else "No matching local records were found."
        if len(records) > 30:
            body += f"\n…and {len(records) - 30} more results."
        messagebox.showinfo("Search results", body, parent=self)

    def _build_shell(self):
        self.configure(bg=self.theme["bg"])
        self.sidebar = tk.Frame(self, bg=self.theme["panel"], width=72 if self.sidebar_collapsed else 205)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        toggle = tk.Button(self.sidebar, text="☰", command=self.toggle_sidebar, takefocus=True,
                           bg=self.theme["panel2"], fg=self.theme["fg"], relief="flat", bd=0,
                           padx=8, pady=5, font=("Segoe UI", 11))
        toggle.pack(anchor="e", padx=8, pady=(10, 0))
        self.sidebar_brand = tk.Frame(self.sidebar, bg=self.theme["panel"])
        brand = self.sidebar_brand
        brand.pack(fill="x", padx=12 if self.sidebar_collapsed else 16,
                   pady=(12, 14) if self.sidebar_collapsed else (22, 18))
        brand = tk.Frame(self.sidebar, bg=self.theme["panel"])
        brand.pack(fill="x", padx=16, pady=(22, 18))
        try:
            logo = tk.PhotoImage(file=str(resource_path("DailyFit.png")))
            self.brand_logo = logo.subsample(max(1, logo.width() // 38), max(1, logo.height() // 38))
            tk.Label(brand, image=self.brand_logo, bg=self.theme["panel"]).pack(side="left", padx=(0, 9))
        except (tk.TclError, OSError):
            pass
        self.sidebar_brand_text = tk.Frame(brand, bg=self.theme["panel"])
        if not self.sidebar_collapsed:
            self.sidebar_brand_text.pack(side="left", fill="x", expand=True)
        tk.Label(self.sidebar_brand_text, text="DAILYFIT", bg=self.theme["panel"],
                 fg=self.theme["fg"], font=("Segoe UI", 18, "bold")).pack(anchor="w")
        tk.Label(self.sidebar_brand_text, text=self.translate("Personal routine & wellness"), bg=self.theme["panel"],
                 fg=self.theme["muted"], font=("Segoe UI", 8)).pack(anchor="w", pady=(2, 0))
        self.nav_buttons = {}
        self.nav_symbols = {}
        for name, symbol in [
            ("Dashboard", "⌂"), ("Timetable", "▦"), ("Tasks", "✓"), ("Study", "📘"),
            ("Habits", "★"), ("History", "◷"), ("Trainer", "◉"), ("Calendar", "▣"),
            ("Notes", "✎"), ("Settings", "⚙")
        ]:
            b = tk.Button(self.sidebar, text=(symbol if self.sidebar_collapsed else f"  {symbol}   {name}"),
                          anchor="center" if self.sidebar_collapsed else "w", takefocus=True,
                          command=lambda n=name: self.show_page(n),
                          bg=self.theme["panel"], fg=self.theme["fg"],
                          activebackground=self.theme["panel2"],
                          activeforeground=self.theme["fg"], relief="flat",
                           bd=0, padx=8 if self.sidebar_collapsed else 14, pady=10,
                           font=("Segoe UI", 11))
            if not self.sidebar_collapsed:
                b.configure(text=f"  {symbol}   {self.translate(name)}")
            b.pack(fill="x", padx=6 if self.sidebar_collapsed else 10, pady=2)
            self.nav_buttons[name] = b
            self.nav_symbols[name] = symbol
            self.add_tooltip(b, self.translate(f"Open the {name} page"))
        tk.Frame(self.sidebar, bg=self.theme["border"], height=1).pack(fill="x", padx=10, pady=16)
        tk.Label(self.sidebar, text=f"Version {APP_VERSION}", bg=self.theme["panel"],
                 fg=self.theme["muted"], font=("Segoe UI", 9)).pack(side="bottom", anchor="center" if self.sidebar_collapsed else "w", padx=8 if self.sidebar_collapsed else 20, pady=16)

        self.main = tk.Frame(self, bg=self.theme["bg"])
        self.main.pack(side="right", fill="both", expand=True)
        self.header = tk.Frame(self.main, bg=self.theme["bg"])
        self.header.pack(fill="x", padx=26, pady=(22, 12))
        self.header_title = tk.Label(self.header, text=self.translate("Dashboard"), bg=self.theme["bg"],
                                     fg=self.theme["fg"], font=("Segoe UI", 22, "bold"))
        self.header_title.pack(side="left")
        self.header_date = tk.Label(self.header, text=self.header_date_text(),
                                    bg=self.theme["bg"], fg=self.theme["muted"],
                                    font=("Segoe UI", 10))
        self.header_date.pack(side="right", pady=8)
        page_container = tk.Frame(self.main, bg=self.theme["bg"])
        page_container.pack(fill="both", expand=True, padx=(26, 14), pady=(0, 16))
        self.page_scroll_canvas = tk.Canvas(page_container, bg=self.theme["bg"], highlightthickness=0)
        page_scroll = ttk.Scrollbar(page_container, orient="vertical", command=self.page_scroll_canvas.yview)
        self.page_scroll_canvas.configure(yscrollcommand=page_scroll.set)
        self.page_scroll_canvas.pack(side="left", fill="both", expand=True)
        page_scroll.pack(side="right", fill="y")
        self.page_host = tk.Frame(self.page_scroll_canvas, bg=self.theme["bg"])
        self.page_window = self.page_scroll_canvas.create_window((0, 0), window=self.page_host, anchor="nw")
        self.page_host.bind("<Configure>", lambda _e: self.page_scroll_canvas.configure(scrollregion=self.page_scroll_canvas.bbox("all")))
        self.page_scroll_canvas.bind("<Configure>", lambda event: self.page_scroll_canvas.itemconfigure(self.page_window, width=event.width))
        try:
            style = ttk.Style(self)
            style.theme_use("clam")
            style.configure("Treeview", background=self.theme["panel"], foreground=self.theme["fg"],
                            fieldbackground=self.theme["panel"], rowheight=28, borderwidth=0)
            style.configure("Treeview.Heading", background=self.theme["panel2"], foreground=self.theme["fg"],
                            font=("Segoe UI", 9, "bold"), relief="flat")
            style.map("Treeview", background=[("selected", self.theme["accent"])],
                      foreground=[("selected", "#111827")])
            style.configure("TCombobox", fieldbackground=self.theme["panel2"], foreground=self.theme["fg"],
                            background=self.theme["panel2"], arrowcolor=self.theme["fg"])
            style.configure("TNotebook", background=self.theme["bg"], borderwidth=0)
            style.configure("TNotebook.Tab", background=self.theme["panel2"], foreground=self.theme["fg"],
                            padding=(12, 7))
            style.map("TNotebook.Tab", background=[("selected", self.theme["accent"])])
        except tk.TclError:
            pass

    def rebuild_theme(self):
        for widget in self.winfo_children():
            widget.destroy()
        self.theme = self.resolve_theme()
        try:
            self.tk.call("tk", "scaling", min(1.35, max(0.85, float(DATA.get("font_scale", 1.0)))) )
        except (tk.TclError, TypeError, ValueError):
            pass
        self._build_shell()
        self.show_page(self.current_page)

    def _is_inside_page(self, widget):
        """Return whether a widget belongs to the main scrollable page."""
        while widget is not None:
            if widget in {getattr(self, "page_host", None), getattr(self, "page_scroll_canvas", None)}:
                return True
            widget = getattr(widget, "master", None)
        return False

    def on_page_mousewheel(self, event, button_direction=0):
        """Scroll the page from a mouse wheel or touchpad, even over child controls."""
        if not self._is_inside_page(getattr(event, "widget", None)):
            return None
        if button_direction:
            units = -3 if button_direction > 0 else 3
        else:
            delta = getattr(event, "delta", 0) or 0
            if not delta:
                return None
            # Windows mouse wheels report 120 per notch; touchpads send smaller
            # deltas, so carry fractions forward instead of dropping them.
            self._wheel_remainder += (-float(delta) / 120.0) * 3.0
            units = int(self._wheel_remainder)
            self._wheel_remainder -= units
            if not units:
                return "break"

        widget = getattr(event, "widget", None)
        while widget is not None and widget is not self.page_host:
            if widget is not self.page_scroll_canvas and str(widget.winfo_class()) in {"Text", "Treeview", "Listbox"}:
                try:
                    first, last = widget.yview()
                    if first > 0 or last < 1:
                        widget.yview_scroll(units, "units")
                        return "break"
                except (tk.TclError, AttributeError):
                    pass
            widget = getattr(widget, "master", None)
        self.page_scroll_canvas.yview_scroll(units, "units")
        return "break"

    def on_page_scroll_key(self, event):
        """Support page scrolling with Page Up/Down and Ctrl+Home/End."""
        if not self._is_inside_page(self.focus_get()):
            return None
        focus = self.focus_get()
        if focus is not None and str(focus.winfo_class()) in {
                "Entry", "TEntry", "Text", "TCombobox", "Spinbox", "Treeview", "Listbox"}:
            return None
        if event.keysym == "Prior":
            self.page_scroll_canvas.yview_scroll(-1, "pages")
        elif event.keysym == "Next":
            self.page_scroll_canvas.yview_scroll(1, "pages")
        elif event.keysym == "Home":
            self.page_scroll_canvas.yview_moveto(0)
        elif event.keysym == "End":
            self.page_scroll_canvas.yview_moveto(1)
        else:
            return None
        return "break"

    def toggle_sidebar(self):
        self.sidebar_collapsed = not self.sidebar_collapsed
        DATA["sidebar_collapsed"] = self.sidebar_collapsed
        save_data()
        self.rebuild_theme()

    def handle_page_shortcut(self, event):
        key = str(event.keysym)
        page = DATA.get("page_shortcuts", {}).get(key)
        if page in {"Dashboard", "Timetable", "Tasks", "Study", "Habits", "History", "Trainer", "Calendar", "Notes", "Settings"}:
            self.show_page(page)
            return "break"

    def open_compact_widget(self):
        """Open a small, optional always-on-top window with today's study totals."""
        if getattr(self, "compact_widget", None) is not None:
            try:
                if self.compact_widget.winfo_exists():
                    self.compact_widget.deiconify()
                    self.compact_widget.lift()
                    return
            except tk.TclError:
                pass
        window = tk.Toplevel(self)
        self.compact_widget = window
        window.title("DailyFit study widget")
        window.geometry(DATA.get("compact_widget_geometry") or "300x190")
        window.resizable(False, False)
        window.attributes("-topmost", True)
        window.configure(bg=self.theme["panel"])
        self.label(window, "TODAY'S STUDY", 9, self.theme["muted"], True, bg=self.theme["panel"]).pack(anchor="w", padx=14, pady=(12, 2))
        totals = study_totals(DATA.get("focus_sessions", {}))
        self.label(window, f"{totals['today']} minutes", 22, self.theme["fg"], True, bg=self.theme["panel"]).pack(anchor="w", padx=14)
        done, total = chapter_progress(DATA.get("study_chapters", []))
        self.label(window, f"Chapters: {done}/{total} complete", 10, self.theme["muted"], bg=self.theme["panel"]).pack(anchor="w", padx=14, pady=(0, 8))
        row = tk.Frame(window, bg=self.theme["panel"])
        row.pack(fill="x", padx=10, pady=4)
        self.button(row, "Open Study", lambda: (window.destroy(), self.show_page("Study"))).pack(side="left")
        self.button(row, "Close", window.destroy).pack(side="right")
        window.protocol("WM_DELETE_WINDOW", lambda: self.close_compact_widget(window))
        window.bind("<Destroy>", lambda event: setattr(self, "compact_widget", None)
                    if event.widget is window else None, add="+")
        window.bind("<Configure>", lambda event: self.save_widget_geometry(event, window), add="+")

    def save_widget_geometry(self, event, window):
        if event.widget is window and window.winfo_exists():
            DATA["compact_widget_geometry"] = window.geometry()

    def close_compact_widget(self, window):
        try:
            DATA["compact_widget_geometry"] = window.geometry()
            save_data()
        except (tk.TclError, OSError):
            pass
        window.destroy()

    def card(self, parent, padx=16, pady=13):
        density = DATA.get("ui_density", "Comfortable")
        scale = 0.82 if density == "Compact" else 1.15 if density == "Spacious" else 1.0
        frame = tk.Frame(parent, bg=self.theme["panel"], highlightbackground=self.theme["border"],
                         highlightthickness=1)
        frame.pack(fill="x", pady=6)
        inner = tk.Frame(frame, bg=self.theme["panel"])
        inner.pack(fill="both", expand=True, padx=max(10, int(padx * scale)), pady=max(8, int(pady * scale)))
        return frame, inner

    def label(self, parent, text, size=11, color=None, bold=False, **kwargs):
        try:
            scaled_size = max(8, int(size * float(DATA.get("font_scale", 1.0))))
        except (TypeError, ValueError):
            scaled_size = size
        return tk.Label(parent, text=self.translate(text), bg=kwargs.pop("bg", self.theme["bg"]),
                        fg=color or self.theme["fg"],
                        font=("Segoe UI", scaled_size, "bold" if bold else "normal"),
                        anchor=kwargs.pop("anchor", "w"), justify="left", **kwargs)

    def button(self, parent, text, command, primary=False, **kwargs):
        density = DATA.get("ui_density", "Comfortable")
        scale = 0.9 if density == "Compact" else 1.12 if density == "Spacious" else 1.0
        return tk.Button(parent, text=self.translate(text), command=command,
                         bg=self.theme["accent"] if primary else self.theme["panel2"],
                         fg="#111827" if primary else self.theme["fg"],
                         activebackground=self.theme["accent"],
                         activeforeground="#111827" if primary else self.theme["fg"],
                         relief="flat", bd=0, padx=int(13 * scale), pady=int(8 * scale),
                         font=("Segoe UI", max(8, int(10 * float(DATA.get("font_scale", 1.0)))), "bold" if primary else "normal"), **kwargs)

    def add_tooltip(self, widget, message):
        message = self.translate(message)
        state = {"window": None}
        def show(_event=None):
            if state["window"] is not None or not widget.winfo_exists():
                return
            tip = tk.Toplevel(self)
            tip.wm_overrideredirect(True)
            tip.configure(bg=self.theme["panel2"])
            x = widget.winfo_rootx() + 8
            y = widget.winfo_rooty() + widget.winfo_height() + 3
            tip.geometry(f"+{x}+{y}")
            tk.Label(tip, text=message, bg=self.theme["panel2"], fg=self.theme["fg"],
                     font=("Segoe UI", 9), padx=8, pady=4).pack()
            state["window"] = tip
        def hide(_event=None):
            if state["window"] is not None:
                try:
                    state["window"].destroy()
                except tk.TclError:
                    pass
                state["window"] = None
        widget.bind("<Enter>", show, add="+")
        widget.bind("<Leave>", hide, add="+")

    def show_page(self, page):
        if self.current_page == "Notes" and page != "Notes" and self.notes_dirty:
            choice = messagebox.askyesnocancel("Unsaved note", "Save your note before leaving this page?", parent=self)
            if choice is None:
                return
            if choice:
                self.save_notes()
                if self.notes_dirty:
                    return
            else:
                self.notes_dirty = False
        if self.current_page == "Timetable" and page != "Timetable" and self.schedule_dirty:
            choice = messagebox.askyesnocancel("Unsaved timetable", "Save your timetable before leaving this page?", parent=self)
            if choice is None:
                return
            if choice:
                self.save_schedule()
                if self.schedule_dirty:
                    return
            else:
                self.schedule_dirty = False
        if self.dashboard_period_timer is not None:
            try:
                self.after_cancel(self.dashboard_period_timer)
            except tk.TclError:
                pass
            self.dashboard_period_timer = None
        if self.dashboard_live_timer is not None:
            try:
                self.after_cancel(self.dashboard_live_timer)
            except tk.TclError:
                pass
            self.dashboard_live_timer = None
        self.current_page = page
        self.header_title.config(text=self.translate(page))
        self.header_date.config(text=self.header_date_text())
        for name, button in self.nav_buttons.items():
            button.configure(bg=self.theme["panel2"] if name == page else self.theme["panel"],
                             fg=self.theme["accent"] if name == page else self.theme["fg"])
        for widget in self.page_host.winfo_children():
            widget.destroy()
        self.page_scroll_canvas.yview_moveto(0)
        getattr(self, f"page_{page.lower()}")()

    def active_mode(self):
        today = date.today()
        key = today.isoformat()
        override = DATA.get("day_modes", {}).get(key)
        if override == "home":
            return "home_schedule", "Home day — school missed"
        if override == "school":
            return "weekday_schedule", "School day"
        if override == "weekend":
            return "weekend_schedule", "Weekend plan"
        if override == "holiday":
            return "holiday_schedule", "Holiday plan"
        if key in DATA.get("school_closures", []):
            return "holiday_schedule", "School closed — holiday timetable"
        if key in DATA.get("api_school_holidays", []):
            return "holiday_schedule", "Public holiday — holiday timetable"
        if date_is_weekend(today):
            return "weekend_schedule", "Weekend timetable"
        return "weekday_schedule", "School-day timetable"

    def page_dashboard(self):
        mode_key, mode_title = self.active_mode()
        heading = tk.Frame(self.page_host, bg=self.theme["bg"])
        heading.pack(fill="x", pady=(0, 8))
        self.label(heading, mode_title, 14, self.theme["accent"], True).pack(anchor="w")
        self.label(heading, "Your day, your pace. Adjust your plan whenever needed.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(3, 0))

        if not DATA.get("setup_complete"):
            _, setup = self.card(self.page_host)
            self.label(setup, "WELCOME TO DAILYFIT", 10, self.theme["muted"], True).pack(anchor="w")
            self.label(setup, "Your suggested school, home, weekend, and holiday plans are ready. Personal records stay on this computer.",
                       10, self.theme["fg"], wraplength=670).pack(anchor="w", pady=5)
            self.button(setup, "Quick setup guide", self.first_run_setup, primary=True).pack(anchor="w")

        if mode_key == "weekday_schedule":
            self.button(heading, "I missed school today", self.confirm_school_skipped,
                        primary=True).pack(anchor="e", pady=4)
        elif DATA.get("day_modes", {}).get(day_key()) == "home":
            self.button(heading, "Undo — use school-day timetable",
                        self.undo_school_skipped).pack(anchor="e", pady=4)

        self.dashboard_cards_host = tk.Frame(self.page_host, bg=self.theme["bg"])
        self.dashboard_cards_host.pack(fill="both", expand=True)
        self.dashboard_card_frames = {}
        dashboard_widgets = DATA.get("dashboard_widgets", DEFAULTS["dashboard_widgets"])

        if dashboard_widgets.get("live_clock", True):
            clock_frame, clock_inner = self.card(self.dashboard_cards_host)
            self.dashboard_card_frames["live_clock"] = clock_frame
            self.label(clock_inner, "LIVE TIME AND EXAM COUNTDOWN", 9, self.theme["muted"], True).pack(anchor="w")
            self.dashboard_live_time = self.label(clock_inner, "--:--:--", 25, self.theme["accent"], True)
            self.dashboard_live_time.pack(anchor="w", pady=(3, 0))
            self.dashboard_live_date = self.label(clock_inner, "", 10, self.theme["muted"])
            self.dashboard_live_date.pack(anchor="w")
            self.dashboard_exam_countdown = self.label(clock_inner, "Checking exam dates…", 11, self.theme["fg"], True,
                                                        wraplength=700)
            self.dashboard_exam_countdown.pack(anchor="w", pady=(8, 0))
            exam_actions = tk.Frame(clock_inner, bg=self.theme["panel"])
            exam_actions.pack(anchor="w", pady=(8, 0))
            self.button(exam_actions, "Add exam countdown", self.add_exam_countdown, primary=True).pack(side="left", padx=(0, 6))
            self.button(exam_actions, "Manage exam countdowns", self.manage_exam_countdowns).pack(side="left")
        else:
            self.dashboard_live_time = None
            self.dashboard_live_date = None
            self.dashboard_exam_countdown = None

        if dashboard_widgets.get("counters", True):
            counter_frame, inner = self.card(self.dashboard_cards_host)
            self.dashboard_card_frames["counters"] = counter_frame
            self.label(inner, "DAILY COUNTERS", 9, self.theme["muted"], True).pack(anchor="w")
            counts = DATA.setdefault("counts", {}).setdefault(day_key(), {})
            row = tk.Frame(inner, bg=self.theme["panel"])
            row.pack(fill="x", pady=(8, 0))
            for name in DATA.get("activities", []):
                value = counts.get(name, 0)
                meta = DATA.setdefault("counter_meta", {}).get(name, {})
                icon = meta.get("icon", "•")
                unit = meta.get("unit", "")
                cell = tk.Frame(row, bg=self.theme["panel2"])
                cell.pack(side="left", fill="both", expand=True, padx=4)
                tk.Label(cell, text=f"{icon}  {name}", bg=self.theme["panel2"], fg=self.theme["muted"],
                         font=("Segoe UI", 9), wraplength=120).pack(padx=8, pady=(8, 0))
                goal = int(DATA.setdefault("counter_goals", {}).get(name, 0) or 0)
                goal_text = f" / {goal}" if goal else ""
                shown_value = f"{value}{goal_text} {unit}".strip()
                tk.Label(cell, text=shown_value, bg=self.theme["panel2"], fg=self.theme["fg"],
                         font=("Segoe UI", 18, "bold")).pack(pady=3)
                step = int(DATA.get("water_step", 300)) if name.lower().startswith("water") else 1
                quick = tk.Frame(cell, bg=self.theme["panel2"])
                quick.pack(pady=(0, 8))
                self.button(quick, f"+{step}", lambda n=name, s=step: self.change_count(n, s),
                            primary=True).pack(side="left", padx=2)
                self.button(quick, f"−{step}", lambda n=name, s=step: self.change_count(n, -s)).pack(side="left", padx=2)
                if goal > 0:
                    ratio = min(1.0, max(0.0, float(value) / goal))
                    ttk.Progressbar(cell, maximum=100, value=ratio * 100).pack(fill="x", padx=8, pady=(0, 8))
            self.button(inner, "+ Add my own counter", self.add_counter).pack(anchor="w", pady=(10, 0))
            self.button(inner, "Set counter goal", self.set_counter_goal).pack(anchor="w", pady=(4, 0))
            self.button(inner, "Undo last counter change", self.undo_last_count).pack(anchor="w", pady=(4, 0))

        schedule = self.get_schedule(mode_key)
        if dashboard_widgets.get("timetable", True):
            timetable_frame, inner = self.card(self.dashboard_cards_host)
            self.dashboard_card_frames["timetable"] = timetable_frame
            self.label(inner, "TODAY'S TIMETABLE", 9, self.theme["muted"], True).pack(anchor="w")
            now_text = datetime.now().strftime("%H:%M")
            upcoming = [(t, a) for t, a in schedule if t >= now_text]
            for clock, activity in (upcoming[:5] or schedule[-3:]):
                line = tk.Frame(inner, bg=self.theme["panel"])
                line.pack(fill="x", pady=3)
                progress_key = f"{day_key()}|{mode_key}|{clock}"
                is_done = progress_key in DATA.setdefault("completed_schedule", [])
                item_meta = DATA.get("schedule_item_meta", {}).get(activity, {})
                tk.Label(line, text=self.display_clock(clock), bg=self.theme["panel"], fg=self.theme["accent"],
                         width=7, anchor="w", font=("Segoe UI", 10, "bold")).pack(side="left")
                tag_text = "  ·  " + item_meta.get("tags", "") if item_meta.get("tags") else ""
                item_color = item_meta.get("color", self.theme["fg"])
                if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(item_color)):
                    item_color = self.theme["fg"]
                tk.Label(line, text=activity + tag_text, bg=self.theme["panel"], fg=item_color,
                         anchor="w", font=("Segoe UI", 10)).pack(side="left", padx=8)
                self.button(line, "Done" if is_done else "Mark done",
                            lambda k=mode_key, t=clock: self.toggle_schedule_complete(k, t)).pack(side="right", padx=2)
                self.button(line, "Skip / move",
                            lambda k=mode_key, t=clock, a=activity: self.skip_or_reschedule(k, t, a)).pack(side="right", padx=2)
            self.button(inner, "Edit timetable", lambda: self.show_page("Timetable")).pack(anchor="e", pady=(8, 0))

        if dashboard_widgets.get("periods", True):
            period_frame, period_inner = self.card(self.dashboard_cards_host)
            self.dashboard_card_frames["periods"] = period_frame
            self.label(period_inner, "NOW AND NEXT PERIOD", 9, self.theme["muted"], True).pack(anchor="w")
            self.label(period_inner, "CURRENT PERIOD", 9, self.theme["accent"], True).pack(anchor="w", pady=(8, 0))
            self.dashboard_current_period = self.label(period_inner, "Checking timetable…", 11, self.theme["fg"], True)
            self.dashboard_current_period.pack(anchor="w", pady=(2, 4))
            self.dashboard_current_progress = ttk.Progressbar(period_inner, maximum=100, value=0)
            self.dashboard_current_progress.pack(fill="x", pady=(0, 4))
            self.label(period_inner, "NEXT PERIOD", 9, self.theme["accent"], True).pack(anchor="w", pady=(5, 0))
            self.dashboard_next_period = self.label(period_inner, "Checking timetable…", 11, self.theme["fg"], True)
            self.dashboard_next_period.pack(anchor="w", pady=(2, 4))
            self.refresh_dashboard_periods()
        else:
            self.dashboard_current_period = None
            self.dashboard_current_progress = None

        if dashboard_widgets.get("exams", True):
            exam_frame, exam_inner = self.card(self.dashboard_cards_host)
            self.dashboard_card_frames["exams"] = exam_frame
            self.label(exam_inner, "UPCOMING EXAMS", 9, self.theme["muted"], True).pack(anchor="w")
            upcoming_exams = []
            for task in DATA.get("tasks", []):
                if not isinstance(task, dict) or task.get("archived") or task.get("status") == "Done":
                    continue
                due = task.get("due", "")
                if str(task.get("subject", "")).casefold() not in {"exam", "test"} or not due:
                    continue
                try:
                    remaining = (date.fromisoformat(due) - date.today()).days
                except (ValueError, TypeError):
                    continue
                if remaining >= 0:
                    upcoming_exams.append((remaining, task.get("title", "Exam"), due))
            for remaining, title, due in sorted(upcoming_exams)[:5]:
                label = "Today" if remaining == 0 else f"in {remaining} days"
                self.label(exam_inner, f"{due}  ·  {title}  ·  {label}", 10, self.theme["fg"]).pack(anchor="w", pady=2)
            if not upcoming_exams:
                self.label(exam_inner, "No upcoming exam tasks. Add a task with subject Exam and a due date.",
                           9, self.theme["muted"]).pack(anchor="w", pady=3)
            self.button(exam_inner, "Open exam tasks", lambda: self.show_page("Tasks")).pack(anchor="e", pady=(5, 0))

        if dashboard_widgets.get("nepali", True):
            patro_frame, inner = self.card(self.dashboard_cards_host)
            self.dashboard_card_frames["nepali"] = patro_frame
            self.label(inner, "NEPALI PATRO", 9, self.theme["muted"], True).pack(anchor="w")
            if NepaliDate is not None:
                bs_today = NepaliDate.from_date(date.today())
                month_label = NEPALI_MONTHS_NE.get(bs_today.month, "")
                today_text = f"{self.nepali_digits(bs_today.year)} {month_label} {self.nepali_digits(bs_today.day)}"
                self.label(inner, today_text, 12, self.theme["fg"], True).pack(anchor="w", pady=4)
            else:
                self.label(inner, "Install the free NepDate calendar package to show BS dates.",
                           10, self.theme["muted"]).pack(anchor="w", pady=4)
            self.button(inner, "Open Nepali calendar", lambda: self.show_page("Calendar")).pack(anchor="e")
        self.apply_dashboard_order()
        self.refresh_dashboard_live()

    def apply_dashboard_order(self):
        if not hasattr(self, "dashboard_card_frames"):
            return
        valid = list(self.dashboard_card_frames)
        saved = DATA.get("dashboard_order", [])
        order = [key for key in saved if key in valid] + [key for key in valid if key not in saved]
        for frame in self.dashboard_card_frames.values():
            frame.pack_forget()
        for key in order:
            self.dashboard_card_frames[key].pack(fill="x", pady=6)

    def refresh_dashboard_live(self):
        """Refresh the local clock and nearest saved or task-based exam countdown once a second."""
        self.dashboard_live_timer = None
        try:
            if self.current_page != "Dashboard" or not self.dashboard_live_time.winfo_exists():
                return
        except (AttributeError, tk.TclError):
            return
        now = datetime.now()
        clock_text = now.strftime("%I:%M:%S %p").lstrip("0") if DATA.get("time_format") == "12h" else now.strftime("%H:%M:%S")
        self.dashboard_live_time.config(text=clock_text)
        self.dashboard_live_date.config(text=now.strftime("%A, %d %B %Y"))
        exams = []
        for item in DATA.get("exam_countdowns", []):
            if not isinstance(item, dict):
                continue
            countdown = exam_countdown(item.get("date", ""), item.get("exam_time", ""), now)
            if countdown is None or countdown["started"]:
                continue
            exams.append((max(0, countdown["seconds"]), str(item.get("title", "Exam")),
                          item.get("date", ""), item.get("exam_time", ""), countdown))
        for task in DATA.get("tasks", []):
            if not isinstance(task, dict) or task.get("archived") or task.get("status") == "Done":
                continue
            if str(task.get("subject", "")).casefold() not in {"exam", "test"} or not task.get("due"):
                continue
            countdown = exam_countdown(task.get("due", ""), task.get("exam_time", ""), now)
            if countdown is None or countdown["started"]:
                continue
            exams.append((max(0, countdown["seconds"]), str(task.get("title", "Exam")),
                          task.get("due", ""), task.get("exam_time", ""), countdown))
        if exams:
            _sort, title, exam_date, exam_time, countdown = min(exams, key=lambda row: (row[0], row[1].casefold()))
            lead = "EXAM DAY" if countdown["is_today"] else "NEXT EXAM"
            timer = ("Exam day" if countdown["is_today"] and not countdown["has_time"] else
                     f"{countdown['days']}d {countdown['hours']:02}h {countdown['minutes']:02}m {countdown['remaining_seconds']:02}s")
            time_label = f" · {format_exam_time_12h(exam_time)}" if exam_time else ""
            self.dashboard_exam_countdown.config(
                text=f"{lead} · {title} · {exam_date_label(exam_date)}{time_label} · {timer}")
        else:
            self.dashboard_exam_countdown.config(
                text="No upcoming exams · add an exam countdown or an Exam/Test task with a due date.")
        self.dashboard_live_timer = self.after(1000, self.refresh_dashboard_live)

    def add_exam_countdown(self):
        self.open_exam_countdown_form()

    def manage_exam_countdowns(self):
        window = tk.Toplevel(self)
        window.title("Exam countdowns")
        window.transient(self)
        window.geometry("560x390")
        window.configure(bg=self.theme["bg"])
        self.label(window, "EXAM COUNTDOWNS", 14, self.theme["accent"], True).pack(anchor="w", padx=16, pady=(14, 8))
        self.label(window, "Dates use the Bikram Sambat calendar. Optional start times use 12-hour AM/PM.",
                   9, self.theme["muted"]).pack(anchor="w", padx=16, pady=(0, 8))
        frame = tk.Frame(window, bg=self.theme["panel"])
        frame.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        tree = ttk.Treeview(frame, columns=("date", "time"), show="tree headings", height=9)
        tree.heading("#0", text="Exam")
        tree.heading("date", text="BS date")
        tree.heading("time", text="Start time")
        tree.column("#0", width=220)
        tree.column("date", width=170, anchor="center")
        tree.column("time", width=110, anchor="center")
        tree_items = {}
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        def refresh():
            tree_items.clear()
            for row in tree.get_children():
                tree.delete(row)
            for index, item in enumerate(DATA.get("exam_countdowns", [])):
                if not isinstance(item, dict):
                    continue
                exam_time = item.get("exam_time", "")
                try:
                    shown_time = format_exam_time_12h(exam_time) if exam_time else "Date only"
                except ValueError:
                    shown_time = "Check time"
                item_id = str(item.get("id") or f"exam-{index}")
                row_id = item_id
                suffix = 1
                while row_id in tree_items:
                    suffix += 1
                    row_id = f"{item_id}-{suffix}"
                tree_items[row_id] = item
                tree.insert("", "end", iid=row_id,
                            text=str(item.get("title", "Exam")),
                            values=(exam_date_label(item.get("date", "")), shown_time))
            if self.current_page == "Dashboard":
                self.refresh_dashboard_live()

        def selected():
            selection = tree.selection()
            if not selection:
                return None
            return tree_items.get(selection[0])

        actions = tk.Frame(window, bg=self.theme["bg"])
        actions.pack(fill="x", padx=16, pady=(0, 14))
        self.button(actions, "Add", lambda: self.open_exam_countdown_form(parent=window, on_saved=refresh),
                    primary=True).pack(side="left", padx=(0, 6))

        def edit_selected():
            item = selected()
            if item is None:
                messagebox.showinfo("Exam countdowns", "Select an exam first.", parent=window)
                return
            self.open_exam_countdown_form(item, parent=window, on_saved=refresh)

        def delete_selected():
            item = selected()
            if item is None:
                messagebox.showinfo("Exam countdowns", "Select an exam first.", parent=window)
                return
            if not messagebox.askyesno("Delete exam countdown",
                                       f"Remove the countdown for {item.get('title', 'this exam')}?",
                                       parent=window):
                return
            DATA["exam_countdowns"] = [row for row in DATA.get("exam_countdowns", []) if row is not item]
            save_data()
            refresh()

        self.button(actions, "Edit", edit_selected).pack(side="left", padx=3)
        self.button(actions, "Delete", delete_selected).pack(side="left", padx=3)
        self.button(actions, "Close", window.destroy).pack(side="right")
        refresh()

    def open_exam_countdown_form(self, item=None, parent=None, on_saved=None):
        if NepaliDate is None:
            messagebox.showerror("Exam countdown", "The offline Nepali calendar package is not available.",
                                 parent=parent or self)
            return
        parent = parent or self
        window = tk.Toplevel(parent)
        window.title("Edit exam countdown" if item else "Add exam countdown")
        window.transient(parent)
        window.geometry("500x510")
        window.configure(bg=self.theme["bg"])
        self.label(window, "EXAM COUNTDOWN", 14, self.theme["accent"], True).pack(anchor="w", padx=18, pady=(16, 4))
        self.label(window, "Enter the exam date in Bikram Sambat. The countdown runs on this computer.",
                   9, self.theme["muted"]).pack(anchor="w", padx=18, pady=(0, 12))
        form = tk.Frame(window, bg=self.theme["panel"])
        form.pack(fill="both", expand=True, padx=18, pady=(0, 12))

        def field_row(label_text, widget, row):
            tk.Label(form, text=label_text, bg=self.theme["panel"], fg=self.theme["fg"]).grid(
                row=row, column=0, sticky="w", padx=10, pady=7)
            widget.grid(row=row, column=1, sticky="ew", padx=10, pady=7)

        form.grid_columnconfigure(1, weight=1)
        title_var = tk.StringVar(value=str(item.get("title", "") if item else ""))
        field_row("Exam name", ttk.Entry(form, textvariable=title_var), 0)

        try:
            if item:
                bs_date = NepaliDate.from_date(date.fromisoformat(str(item.get("date", ""))))
                year, month, day = int(bs_date.year), int(bs_date.month), int(bs_date.day)
            else:
                upcoming = next_poush_six()
                if upcoming:
                    year, _gregorian = upcoming
                    month, day = 9, 6
                else:
                    bs_today = NepaliDate.from_date(date.today())
                    year, month, day = int(bs_today.year), int(bs_today.month), int(bs_today.day)
        except (TypeError, ValueError, OverflowError):
            bs_today = NepaliDate.from_date(date.today())
            year, month, day = int(bs_today.year), int(bs_today.month), int(bs_today.day)

        year_var = tk.StringVar(value=str(year))
        month_names = [NEPALI_MONTHS_EN.get(index, "") for index in range(1, 13)]
        month_var = tk.StringVar(value=NEPALI_MONTHS_EN.get(month, "Baisakh"))
        day_var = tk.StringVar(value=str(day))
        date_fields = tk.Frame(form, bg=self.theme["panel"])
        year_entry = ttk.Entry(date_fields, textvariable=year_var, width=8)
        month_combo = ttk.Combobox(date_fields, textvariable=month_var, values=month_names, state="readonly", width=12)
        day_entry = ttk.Entry(date_fields, textvariable=day_var, width=5)
        year_entry.pack(side="left")
        month_combo.pack(side="left", padx=5)
        day_entry.pack(side="left")
        field_row("BS year, month, day", date_fields, 1)

        exam_time = str(item.get("exam_time", "") if item else "")
        time_enabled = tk.BooleanVar(value=bool(exam_time))
        hour_value, minute_value, meridiem_value = "08", "00", "AM"
        if exam_time:
            try:
                shown_time = format_exam_time_12h(exam_time)
                parsed_hour, parsed_minute, parsed_meridiem = shown_time.replace(":", " ", 1).split()
                hour_value, minute_value, meridiem_value = parsed_hour, parsed_minute, parsed_meridiem
            except (TypeError, ValueError):
                time_enabled.set(False)
        hour_var = tk.StringVar(value=hour_value)
        minute_var = tk.StringVar(value=minute_value)
        meridiem_var = tk.StringVar(value=meridiem_value)
        time_row = tk.Frame(form, bg=self.theme["panel"])
        time_toggle = tk.Checkbutton(time_row, text="Set start time", variable=time_enabled,
                                     bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                                     activebackground=self.theme["panel"], activeforeground=self.theme["fg"])
        time_toggle.pack(side="left", padx=(0, 8))
        hour_combo = ttk.Combobox(time_row, textvariable=hour_var,
                                  values=[f"{hour:02d}" for hour in range(1, 13)], state="readonly", width=4)
        minute_entry = ttk.Entry(time_row, textvariable=minute_var, width=4)
        meridiem_combo = ttk.Combobox(time_row, textvariable=meridiem_var,
                                      values=["AM", "PM"], state="readonly", width=5)
        hour_combo.pack(side="left")
        tk.Label(time_row, text=":", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        minute_entry.pack(side="left")
        meridiem_combo.pack(side="left", padx=(5, 0))
        field_row("Optional exact time", time_row, 2)

        def set_time_controls(*_args):
            state = "readonly" if time_enabled.get() else "disabled"
            hour_combo.configure(state=state)
            meridiem_combo.configure(state=state)
            minute_entry.configure(state="normal" if time_enabled.get() else "disabled")

        time_enabled.trace_add("write", set_time_controls)
        set_time_controls()
        help_text = ("Leave the time unchecked to count down to the start of the exam date.\n"
                     "Exact times use 12-hour format, such as 8:30 AM or 1:15 PM.")
        tk.Label(form, text=help_text, justify="left", wraplength=420,
                 bg=self.theme["panel"], fg=self.theme["muted"]).grid(
                     row=3, column=0, columnspan=2, sticky="w", padx=10, pady=(8, 14))

        def save_exam():
            title = title_var.get().strip()
            if not title:
                messagebox.showerror("Exam name", "Enter an exam name.", parent=window)
                return
            try:
                bs_year = int(year_var.get().strip())
                bs_month = next(index for index, name in NEPALI_MONTHS_EN.items()
                                if name.casefold() == month_var.get().strip().casefold())
                bs_day = int(day_var.get().strip())
                exam_date = NepaliDate(bs_year, bs_month, bs_day).to_date()
            except Exception:
                messagebox.showerror("Exam date", "Enter a valid Bikram Sambat year, month, and day.", parent=window)
                return
            if exam_date < date.today():
                messagebox.showerror("Exam date", "Choose today or a future date.", parent=window)
                return
            stored_time = ""
            if time_enabled.get():
                try:
                    minute = minute_var.get().strip()
                    if not re.fullmatch(r"\d{2}", minute) or int(minute) > 59:
                        raise ValueError
                    stored_time = parse_exam_time_12h(
                        f"{hour_var.get()}:{minute} {meridiem_var.get()}")
                except ValueError:
                    messagebox.showerror("Exam time", "Choose a valid 12-hour time, such as 8:30 AM.", parent=window)
                    return
            now_text = datetime.now().isoformat(timespec="seconds")
            saved = {
                "id": str(item.get("id") or time.time_ns()) if item else str(time.time_ns()),
                "title": title[:140], "date": exam_date.isoformat(), "exam_time": stored_time,
                "created_at": str(item.get("created_at", "") if item else now_text),
            }
            records = DATA.setdefault("exam_countdowns", [])
            if item:
                for index, old in enumerate(records):
                    if isinstance(old, dict) and (old is item or (
                            item.get("id") and old.get("id") == item.get("id"))):
                        records[index] = saved
                        break
                else:
                    records.append(saved)
            else:
                records.append(saved)
            save_data()
            window.destroy()
            if self.current_page == "Dashboard":
                self.refresh_dashboard_live()
            if on_saved:
                on_saved()

        actions = tk.Frame(window, bg=self.theme["bg"])
        actions.pack(fill="x", padx=18, pady=(0, 16))
        self.button(actions, "Save countdown", save_exam, primary=True).pack(side="left")
        self.button(actions, "Cancel", window.destroy).pack(side="right")
        window.bind("<Escape>", lambda _event: window.destroy())
        window.grab_set()
        title_entry = form.grid_slaves(row=0, column=1)[0]
        title_entry.focus_set()

    def refresh_dashboard_periods(self):
        if self.current_page != "Dashboard":
            return
        try:
            if not self.dashboard_current_period.winfo_exists():
                return
            now = datetime.now()
            mode_key, _mode_title = self.active_mode()
            schedule = self.get_schedule(mode_key, include_duration=True)
            current_minute = now.hour * 60 + now.minute
            current = None
            following = None
            for index, (clock, activity, duration) in enumerate(schedule):
                start_minute = int(clock[:2]) * 60 + int(clock[3:5])
                if start_minute > current_minute and following is None:
                    following = (clock, activity)
                if start_minute <= current_minute:
                    next_start = (int(schedule[index + 1][0][:2]) * 60 + int(schedule[index + 1][0][3:5])
                                  if index + 1 < len(schedule) else start_minute + (duration or 60))
                    end_minute = start_minute + duration if duration else next_start
                    if start_minute <= current_minute < end_minute:
                        current = (clock, activity, duration, start_minute, end_minute)

            if current:
                self.dashboard_current_period.config(
                    text=f"{self.display_clock(current[0])}  •  {current[1]}"
                )
                if self.dashboard_current_progress is not None:
                    elapsed = max(0, current_minute - current[3])
                    total = max(1, current[4] - current[3])
                    self.dashboard_current_progress.configure(value=min(100, elapsed * 100 / total))
            else:
                self.dashboard_current_period.config(text="No scheduled period is happening now.")
                if self.dashboard_current_progress is not None:
                    self.dashboard_current_progress.configure(value=0)

            if following:
                next_start = now.replace(
                    hour=int(following[0][:2]), minute=int(following[0][3:5]), second=0, microsecond=0
                )
                minutes_until = max(1, int(((next_start - now).total_seconds() + 59) // 60))
                self.dashboard_next_period.config(
                    text=f"{self.display_clock(following[0])}  •  {following[1]}  (in {minutes_until} min)"
                )
            else:
                self.dashboard_next_period.config(text="No more periods scheduled today.")
        except (AttributeError, tk.TclError, ValueError, TypeError):
            return
        self.dashboard_period_timer = self.after(30000, self.refresh_dashboard_periods)

    def first_run_setup(self):
        messagebox.showinfo("DailyFit quick setup",
                            "1. Open Timetable to review the suggested routines.\n"
                            "2. Open Calendar to see the offline BS Patro.\n"
                            "3. Use Tasks and Habits only for goals you choose.\n"
                            "4. Settings lets you change reminders, themes, backups, and updates.\n\n"
                            "Your notes and activity records stay on this PC.", parent=self)
        DATA["setup_complete"] = True
        save_data()
        self.show_page("Dashboard")

    def confirm_school_skipped(self):
        yes = messagebox.askyesno(
            "Confirm school status",
            "Did you really miss school today?\n\n"
            "YES  — switch today's plan to your home-day timetable.\n"
            "NO   — keep your school-day timetable.",
            parent=self
        )
        if yes:
            DATA.setdefault("day_modes", {})[day_key()] = "home"
            save_data()
            self.show_page("Dashboard")

    def undo_school_skipped(self):
        if messagebox.askyesno("Change today's timetable",
                               "Switch back to the school-day timetable?", parent=self):
            DATA.setdefault("day_modes", {}).pop(day_key(), None)
            save_data()
            self.show_page("Dashboard")

    def change_count(self, name, step):
        step = int(step)
        counts = DATA.setdefault("counts", {}).setdefault(day_key(), {})
        before = self.counter_value(counts.get(name, 0))
        after = max(0, before + step)
        applied = after - before
        counts[name] = after
        if applied:
            DATA.setdefault("counter_history", []).append({
                "date": day_key(), "time": datetime.now().isoformat(timespec="seconds"),
                "name": name, "delta": applied, "before": before, "after": after,
            })
            DATA["counter_history"] = DATA["counter_history"][-5000:]
        save_data()
        self.show_page("Dashboard")

    def add_counter(self):
        name = simpledialog.askstring("New counter", "What would you like to count?", parent=self)
        if not name or not name.strip():
            return
        clean = name.strip()[:35]
        if clean in DATA.setdefault("activities", []):
            messagebox.showinfo("Counter already exists", "That counter is already on your dashboard.", parent=self)
            return
        unit = simpledialog.askstring("Counter unit", "Optional unit (for example, reps or pages):", parent=self) or ""
        icon = simpledialog.askstring("Counter icon", "Optional emoji or short icon:", initialvalue="•", parent=self) or "•"
        DATA["activities"].append(clean)
        DATA.setdefault("counter_meta", {})[clean] = {"unit": unit.strip()[:18], "icon": icon.strip()[:4] or "•"}
        save_data()
        self.show_page("Dashboard")

    def set_counter_goal(self):
        names = DATA.get("activities", [])
        if not names:
            return
        name = simpledialog.askstring("Counter goal", "Counter name:\n" + ", ".join(names),
                                      initialvalue=names[0], parent=self)
        if not name:
            return
        name = next((item for item in names if item.casefold() == name.strip().casefold()), None)
        if not name:
            messagebox.showerror("Counter goal", "Enter one of the counter names shown.", parent=self)
            return
        current = DATA.setdefault("counter_goals", {}).get(name, 0)
        goal = simpledialog.askinteger("Counter goal", f"Daily target for {name} (0 removes the target):",
                                       initialvalue=int(current or 0), minvalue=0, maxvalue=1000000, parent=self)
        if goal is None:
            return
        if goal:
            DATA["counter_goals"][name] = goal
        else:
            DATA["counter_goals"].pop(name, None)
        save_data()
        self.show_page("Dashboard")

    def undo_last_count(self):
        journal = DATA.setdefault("counter_history", [])
        if not journal:
            messagebox.showinfo("Nothing to undo", "There are no recent counter changes to undo.", parent=self)
            return
        entry = journal.pop()
        record = DATA.setdefault("counts", {}).setdefault(entry.get("date", day_key()), {})
        record[entry.get("name", "")] = self.counter_value(entry.get("before", 0))
        save_data()
        self.show_page("Dashboard")

    def set_water_step(self, value):
        try:
            step = int(value)
            if not 1 <= step <= 2000:
                raise ValueError
        except (TypeError, ValueError):
            messagebox.showerror("Glass size", "Enter a glass amount from 1 to 2000 mL.", parent=self)
            return
        DATA["water_step"] = step
        DATA.setdefault("counter_meta", {}).setdefault("Water (mL)", {}).update(unit="mL", icon="💧")
        if "Water (mL)" not in DATA.setdefault("activities", []):
            DATA["activities"].append("Water (mL)")
        save_data()
        messagebox.showinfo("Saved", f"A water glass is now {step} mL.", parent=self)

    def get_schedule(self, key, include_duration=False):
        try:
            overrides = DATA.get("schedule_overrides", {}).get(day_key(), {})
            weekday = str(date.today().weekday())
            shared = DATA.get(key, [])
            weekday_plan = DATA.get("weekday_schedule_overrides", {}).get(weekday, shared) if key in {"weekday_schedule", "weekend_schedule"} else shared
            lines = overrides.get(key, weekday_plan)
            skipped = set(DATA.get("skipped_schedule", {}).get(day_key(), {}).get(key, []))
            parsed = parse_schedule(lines, include_duration=True)
            return [item for item in parsed if item[0] not in skipped] if include_duration else [item[:2] for item in parsed if item[0] not in skipped]
        except ValueError:
            return []

    def toggle_schedule_complete(self, key, clock):
        progress_key = f"{day_key()}|{key}|{clock}"
        completed = DATA.setdefault("completed_schedule", [])
        if progress_key in completed:
            completed.remove(progress_key)
        else:
            completed.append(progress_key)
        save_data()
        self.show_page("Dashboard")

    def skip_or_reschedule(self, key, clock, activity):
        choice = messagebox.askyesnocancel("Adjust today's plan", "Yes: skip this item. No: move it to another time. Cancel: keep it.", parent=self)
        if choice is None:
            return
        overrides = DATA.setdefault("schedule_overrides", {}).setdefault(day_key(), {})
        lines = overrides.get(key, DATA.get(key, []))
        if choice:
            skipped = DATA.setdefault("skipped_schedule", {}).setdefault(day_key(), {}).setdefault(key, [])
            if clock not in skipped:
                skipped.append(clock)
        else:
            new_clock = simpledialog.askstring("Move activity", "New start time (HH:MM):", initialvalue=clock, parent=self)
            if new_clock is None:
                return
            try:
                datetime.strptime(new_clock.strip(), "%H:%M")
            except ValueError:
                messagebox.showerror("Time format", "Use 24-hour time such as 17:30.", parent=self)
                return
            overrides[key] = [line for line in lines if not line.startswith(clock + " |")]
            overrides[key].append(f"{new_clock.strip()} | {activity}")
            try:
                parse_schedule(overrides[key])
            except ValueError as exc:
                messagebox.showerror("Cannot move activity", str(exc), parent=self)
                overrides[key] = lines
                return
            skipped = DATA.setdefault("skipped_schedule", {}).setdefault(day_key(), {}).setdefault(key, [])
            if clock not in skipped:
                skipped.append(clock)
        save_data()
        self.show_page("Dashboard")

    def page_timetable(self):
        top = tk.Frame(self.page_host, bg=self.theme["bg"])
        top.pack(fill="x")
        self.label(top, "Create separate plans for school days, missed-school days, weekends and holidays.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 10))
        choices = {
            "School day (Mon–Fri)": "weekday_schedule",
            "Home day (school missed)": "home_schedule",
            "Weekend (Sat–Sun)": "weekend_schedule",
            "Holiday / school closed": "holiday_schedule",
        }
        self.schedule_choice = tk.StringVar(value=next(
            (title for title, key in choices.items() if key == self.current_schedule_type),
            "School day (Mon–Fri)"
        ))
        bar = tk.Frame(self.page_host, bg=self.theme["bg"])
        bar.pack(fill="x", pady=5)
        combo = ttk.Combobox(bar, textvariable=self.schedule_choice, values=list(choices),
                             state="readonly", width=32)
        combo.pack(side="left")
        self.schedule_text = tk.Text(self.page_host, height=20, wrap="word",
                                     bg=self.theme["panel"], fg=self.theme["fg"],
                                     insertbackground=self.theme["fg"], relief="flat",
                                     font=("Consolas", 10), padx=12, pady=10)
        self.schedule_text.pack(fill="both", expand=True, pady=8)
        self.schedule_text.bind("<<Modified>>", self.mark_schedule_dirty)
        self.schedule_text.bind("<Control-ButtonPress-1>", self.begin_schedule_drag)
        self.schedule_text.bind("<Control-ButtonRelease-1>", self.finish_schedule_drag)

        def load_choice(_event=None):
            next_key = choices[self.schedule_choice.get()]
            if self.schedule_dirty and next_key != self.current_schedule_type:
                choice = messagebox.askyesnocancel("Unsaved timetable", "Save this timetable before switching plans?", parent=self)
                if choice is None:
                    old_title = next(title for title, key in choices.items() if key == self.current_schedule_type)
                    self.schedule_choice.set(old_title)
                    return
                if choice:
                    self.save_schedule()
                    if self.schedule_dirty:
                        old_title = next(title for title, key in choices.items() if key == self.current_schedule_type)
                        self.schedule_choice.set(old_title)
                        return
                else:
                    self.schedule_dirty = False
            self.current_schedule_type = next_key
            self.schedule_text.delete("1.0", "end")
            self.schedule_text.insert("1.0", "\n".join(DATA.get(self.current_schedule_type, [])))
            self.schedule_text.edit_modified(False)
            self.schedule_dirty = False
        combo.bind("<<ComboboxSelected>>", load_choice)
        load_choice()
        help_text = "Format: 06:30 | Morning study | optional duration in minutes. Ctrl+drag a line to reorder it."
        self.label(self.page_host, help_text, 9, self.theme["muted"]).pack(anchor="w")
        actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        actions.pack(fill="x", pady=8)
        self.button(actions, "Restore suggested plan", self.restore_default_schedule).pack(side="left")
        self.button(actions, "Copy to another plan…", self.copy_schedule).pack(side="left", padx=6)
        self.button(actions, "Import…", self.import_schedule).pack(side="left", padx=3)
        self.button(actions, "Export…", self.export_schedule).pack(side="left", padx=3)
        self.button(actions, "Color / tags / alert…", self.customize_schedule_item).pack(side="left", padx=3)
        self.button(actions, "Save this timetable", self.save_schedule, primary=True).pack(side="right")
        weekday_row = tk.Frame(self.page_host, bg=self.theme["bg"])
        weekday_row.pack(fill="x", pady=(0, 8))
        self.label(weekday_row, "Weekday-specific school plan", 9, self.theme["muted"], bg=self.theme["bg"]).pack(side="left")
        weekday_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        self.schedule_weekday_var = tk.StringVar(value=weekday_names[date.today().weekday()])
        ttk.Combobox(weekday_row, textvariable=self.schedule_weekday_var, values=weekday_names,
                     state="readonly", width=11).pack(side="left", padx=5)
        self.button(weekday_row, "Load weekday plan", self.load_weekday_schedule).pack(side="left", padx=3)
        self.button(weekday_row, "Save as weekday plan", self.save_weekday_schedule).pack(side="left", padx=3)
        self.button(weekday_row, "Use shared plan", self.load_shared_weekday_schedule).pack(side="left", padx=3)
        self.button(weekday_row, "Move line ↑", lambda: self.move_schedule_line(-1)).pack(side="left", padx=3)
        self.button(weekday_row, "Move line ↓", lambda: self.move_schedule_line(1)).pack(side="left", padx=3)

    def schedule_editor_lines(self):
        return [line.strip() for line in self.schedule_text.get("1.0", "end").splitlines() if line.strip()]

    def begin_schedule_drag(self, event):
        self.schedule_drag_source = int(self.schedule_text.index(f"@{event.x},{event.y}").split(".")[0]) - 1
        return "break"

    def finish_schedule_drag(self, event):
        source = getattr(self, "schedule_drag_source", None)
        self.schedule_drag_source = None
        if source is None:
            return "break"
        target = int(self.schedule_text.index(f"@{event.x},{event.y}").split(".")[0]) - 1
        lines = self.schedule_editor_lines()
        if not 0 <= source < len(lines) or not 0 <= target < len(lines) or source == target:
            return "break"
        line = lines.pop(source)
        if source < target:
            target -= 1
        lines.insert(target, line)
        self.schedule_text.delete("1.0", "end")
        self.schedule_text.insert("1.0", "\n".join(lines))
        self.schedule_text.mark_set("insert", f"{target+1}.0")
        self.schedule_text.edit_modified(True)
        self.schedule_dirty = True
        return "break"

    def customize_schedule_item(self):
        try:
            line_number = int(self.schedule_text.index("insert").split(".")[0])
            selected_line = self.schedule_text.get(f"{line_number}.0", f"{line_number}.end").strip()
            parts = [part.strip() for part in selected_line.split("|")]
            if len(parts) < 2 or not parts[1]:
                raise ValueError
            activity = parts[1]
        except (ValueError, tk.TclError):
            messagebox.showinfo("Choose an activity", "Place the cursor on a timetable activity line first.", parent=self)
            return
        meta = DATA.setdefault("schedule_item_meta", {}).get(activity, {})
        tags = simpledialog.askstring("Activity tags", f"Optional tags for {activity} (comma separated):",
                                      initialvalue=meta.get("tags", ""), parent=self)
        if tags is None:
            return
        subject = simpledialog.askstring("Study subject", f"Optional study subject for {activity} (leave blank for none):",
                                         initialvalue=meta.get("subject", ""), parent=self)
        if subject is None:
            return
        color = colorchooser.askcolor(color=meta.get("color") or self.theme["accent"],
                                      title=f"Color for {activity}", parent=self)[1]
        if color is None:
            color = meta.get("color", self.theme["accent"])
        wants_alert = messagebox.askyesno("Activity reminder", f"Send the configured ready alert for {activity}?", parent=self)
        DATA["schedule_item_meta"][activity] = {**meta, "tags": tags.strip()[:100], "color": color,
                                                "subject": subject.strip()[:40]}
        DATA.setdefault("schedule_alerts", {})[activity] = bool(wants_alert)
        save_data()
        messagebox.showinfo("Saved", f"Color, tags, and reminder preference saved for {activity}.", parent=self)

    def load_weekday_schedule(self):
        index = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].index(self.schedule_weekday_var.get())
        lines = DATA.get("weekday_schedule_overrides", {}).get(str(index), DATA.get("weekday_schedule", []))
        self.schedule_text.delete("1.0", "end")
        self.schedule_text.insert("1.0", "\n".join(lines))
        self.schedule_text.edit_modified(False)
        self.schedule_dirty = False

    def load_shared_weekday_schedule(self):
        self.schedule_text.delete("1.0", "end")
        self.schedule_text.insert("1.0", "\n".join(DATA.get("weekday_schedule", [])))
        self.schedule_text.edit_modified(False)
        self.schedule_dirty = False

    def save_weekday_schedule(self):
        lines = self.schedule_editor_lines()
        try:
            parse_schedule(lines, include_duration=True)
        except ValueError as exc:
            messagebox.showerror("Check timetable format", str(exc), parent=self)
            return
        index = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].index(self.schedule_weekday_var.get())
        DATA.setdefault("weekday_schedule_overrides", {})[str(index)] = lines
        save_data()
        self.schedule_dirty = False
        messagebox.showinfo("Saved", f"The {self.schedule_weekday_var.get()} school plan was saved.", parent=self)

    def move_schedule_line(self, offset):
        try:
            current = int(self.schedule_text.index("insert").split(".")[0]) - 1
            lines = self.schedule_editor_lines()
            target = current + offset
            if not 0 <= target < len(lines):
                return
            lines[current], lines[target] = lines[target], lines[current]
            self.schedule_text.delete("1.0", "end")
            self.schedule_text.insert("1.0", "\n".join(lines))
            self.schedule_text.mark_set("insert", f"{target+1}.0")
            self.schedule_text.edit_modified(True)
            self.schedule_dirty = True
        except (tk.TclError, ValueError):
            return

    def export_schedule(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export timetable", defaultextension=".csv",
                                            filetypes=[("CSV timetable", "*.csv"), ("Text timetable", "*.txt")],
                                            initialfile="DailyFit-timetable.csv")
        if not path:
            return
        try:
            parsed = parse_schedule(self.schedule_editor_lines(), include_duration=True)
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["time", "activity", "duration_minutes"])
                for clock, activity, duration in parsed:
                    writer.writerow([clock, activity, duration or ""])
            messagebox.showinfo("Exported", "The timetable was exported.", parent=self)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Export failed", str(exc), parent=self)

    def import_schedule(self):
        path = filedialog.askopenfilename(parent=self, title="Import timetable",
                                          filetypes=[("Timetable files", "*.csv *.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            source = Path(path)
            if source.suffix.lower() == ".csv":
                with source.open("r", newline="", encoding="utf-8-sig") as handle:
                    rows = list(csv.reader(handle))
                if rows and rows[0] and rows[0][0].strip().casefold() in {"time", "start"}:
                    rows = rows[1:]
                lines = [" | ".join(part.strip() for part in row[:3] if part.strip()) for row in rows if len(row) >= 2]
            else:
                lines = [line.strip() for line in source.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
            parse_schedule(lines, include_duration=True)
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            messagebox.showerror("Import failed", f"Could not read that timetable: {exc}", parent=self)
            return
        self.schedule_text.delete("1.0", "end")
        self.schedule_text.insert("1.0", "\n".join(lines))
        self.schedule_text.edit_modified(True)
        self.schedule_dirty = True

    def restore_default_schedule(self):
        if not messagebox.askyesno("Restore suggested timetable", "Replace this timetable with the DailyFit suggested plan?", parent=self):
            return
        DATA[self.current_schedule_type] = list(DEFAULTS[self.current_schedule_type])
        save_data()
        self.schedule_text.delete("1.0", "end")
        self.schedule_text.insert("1.0", "\n".join(DATA[self.current_schedule_type]))
        self.schedule_text.edit_modified(False)
        self.schedule_dirty = False

    def copy_schedule(self):
        choices = {
            "School day": "weekday_schedule", "Home day": "home_schedule",
            "Weekend": "weekend_schedule", "Holiday": "holiday_schedule",
        }
        destination = simpledialog.askstring("Copy timetable", "Copy the current plan to which one?\n" +
                                              " / ".join(choices), parent=self)
        if destination is None:
            return
        key = next((value for label, value in choices.items() if label.casefold() == destination.strip().casefold()), None)
        if not key:
            messagebox.showerror("Choose a plan", "Enter School day, Home day, Weekend, or Holiday.", parent=self)
            return
        if key == self.current_schedule_type:
            messagebox.showinfo("Same plan", "Choose a different timetable type.", parent=self)
            return
        if not messagebox.askyesno("Replace timetable", "Replace the selected plan with a copy of the current editor?", parent=self):
            return
        lines = [line.strip() for line in self.schedule_text.get("1.0", "end").splitlines() if line.strip()]
        try:
            parse_schedule(lines, include_duration=True)
        except ValueError as exc:
            messagebox.showerror("Check timetable format", str(exc), parent=self)
            return
        DATA[key] = lines
        save_data()
        messagebox.showinfo("Copied", "The timetable copy was saved.", parent=self)

    def save_schedule(self):
        lines = [x for x in self.schedule_text.get("1.0", "end").splitlines() if x.strip()]
        try:
            parsed = parse_schedule(lines, include_duration=True)
        except ValueError as exc:
            messagebox.showerror("Check timetable format", str(exc), parent=self)
            return
        DATA[self.current_schedule_type] = [
            f"{t} | {a}" + (f" | {duration}" if duration else "")
            for t, a, duration in parsed
        ]
        save_data()
        self.schedule_dirty = False
        self.schedule_text.edit_modified(False)
        messagebox.showinfo("Saved", "Your timetable has been saved.", parent=self)

    def mark_schedule_dirty(self, _event=None):
        if hasattr(self, "schedule_text") and self.schedule_text.edit_modified():
            self.schedule_dirty = True
            self.schedule_text.edit_modified(False)

    def display_clock(self, value):
        try:
            parsed = datetime.strptime(value, "%H:%M")
            return parsed.strftime("%I:%M %p").lstrip("0") if DATA.get("time_format") == "12h" else value
        except ValueError:
            return value

    def display_event_time(self, event):
        value = str(event.get("time", "") or "")
        if not value:
            return "All day"
        try:
            return format_exam_time_12h(value) if event.get("exam") else self.display_clock(value)
        except ValueError:
            return value

    def page_history(self):
        self.label(
            self.page_host,
            "Review saved counter totals by day, for the last 7 days, month-to-date, and all time.",
            10, self.theme["muted"], wraplength=760
        ).pack(anchor="w", pady=(0, 8))

        controls = tk.Frame(self.page_host, bg=self.theme["bg"])
        controls.pack(fill="x", pady=5)
        self.button(controls, "◀ Previous day", lambda: self.change_history_date(-1)).pack(side="left", padx=(0, 4))
        self.history_date_var = tk.StringVar(value=date.today().isoformat())
        self.history_date_entry = tk.Entry(
            controls, textvariable=self.history_date_var, width=12,
            bg=self.theme["panel"], fg=self.theme["fg"], insertbackground=self.theme["fg"], relief="flat"
        )
        self.history_date_entry.pack(side="left", padx=4, ipady=6)
        self.history_date_entry.bind("<Return>", lambda _event: self.refresh_history())
        self.button(controls, "Show date", self.refresh_history, primary=True).pack(side="left", padx=4)
        self.button(controls, "Today", self.history_today).pack(side="left", padx=4)
        self.button(controls, "Next day ▶", lambda: self.change_history_date(1)).pack(side="left", padx=4)

        self.history_status = self.label(self.page_host, "", 10, self.theme["muted"])
        self.history_status.pack(anchor="w", pady=(4, 2))
        self.history_tree = ttk.Treeview(
            self.page_host,
            columns=("selected_day", "last_7", "month_to_date", "all_time"),
            show="tree headings", height=14, selectmode="browse"
        )
        self.history_tree.heading("#0", text="Counter")
        self.history_tree.column("#0", width=210, anchor="w")
        for column, title, width in (
            ("selected_day", "Selected day", 120),
            ("last_7", "7 days through date", 150),
            ("month_to_date", "Month through date", 150),
            ("all_time", "All time", 120),
        ):
            self.history_tree.heading(column, text=title)
            self.history_tree.column(column, width=width, anchor="e")
        self.history_tree.pack(fill="both", expand=True, pady=6)
        self.label(
            self.page_host,
            "Totals are shown separately for each counter because they can use different units (for example, repetitions and mL).",
            9, self.theme["muted"], wraplength=760
        ).pack(anchor="w", pady=(2, 8))
        trend_card, trend = self.card(self.page_host)
        self.label(trend, "COUNTER TRENDS", 9, self.theme["muted"], True).pack(anchor="w")
        trend_tools = tk.Frame(trend, bg=self.theme["panel"])
        trend_tools.pack(fill="x", pady=(6, 2))
        self.history_counter_var = tk.StringVar(value=(DATA.get("activities") or [""])[0])
        self.history_counter_combo = ttk.Combobox(
            trend_tools, textvariable=self.history_counter_var,
            values=DATA.get("activities", []), state="readonly", width=24
        )
        self.history_counter_combo.pack(side="left")
        self.history_counter_combo.bind("<<ComboboxSelected>>", lambda _event: self.draw_history_chart())
        self.button(trend_tools, "Export counter CSV…", self.export_counter_csv).pack(side="left", padx=8)
        self.history_chart = tk.Canvas(trend, height=170, bg=self.theme["panel"], highlightthickness=0)
        self.history_chart.pack(fill="x", pady=4)
        self.history_chart.bind("<Configure>", lambda _event: self.draw_history_chart())
        self.history_trend_summary = self.label(trend, "", 9, self.theme["muted"], bg=self.theme["panel"])
        self.history_trend_summary.pack(anchor="w")
        self.refresh_history()

    def history_today(self):
        self.history_date_var.set(date.today().isoformat())
        self.refresh_history()

    def change_history_date(self, offset):
        try:
            selected = date.fromisoformat(self.history_date_var.get().strip())
        except ValueError:
            messagebox.showerror("Date format", "Enter a date as YYYY-MM-DD first.", parent=self)
            return
        self.history_date_var.set((selected + timedelta(days=offset)).isoformat())
        self.refresh_history()

    @staticmethod
    def counter_value(value):
        try:
            return max(0, int(value))
        except (ValueError, TypeError, OverflowError):
            return 0

    def refresh_history(self):
        if not hasattr(self, "history_tree") or not self.history_tree.winfo_exists():
            return
        try:
            selected = date.fromisoformat(self.history_date_var.get().strip())
        except ValueError:
            messagebox.showerror("Date format", "Enter a date as YYYY-MM-DD.", parent=self)
            return

        self.history_date_var.set(selected.isoformat())
        for row in self.history_tree.get_children():
            self.history_tree.delete(row)

        raw_counts = DATA.get("counts", {})
        if not isinstance(raw_counts, dict):
            raw_counts = {}
        records = []
        for raw_day, values in raw_counts.items():
            if not isinstance(values, dict):
                continue
            try:
                record_day = date.fromisoformat(str(raw_day))
            except ValueError:
                continue
            records.append((record_day, values))

        activity_names = [
            str(name).strip() for name in DATA.get("activities", [])
            if str(name).strip()
        ]
        historical_names = {
            str(name).strip() for _record_day, values in records for name in values
            if str(name).strip()
        }
        names = activity_names + sorted(historical_names - set(activity_names), key=str.casefold)

        selected_values = next(
            (values for record_day, values in records if record_day == selected), {}
        )
        seven_day_start = selected - timedelta(days=6)
        month_start = selected.replace(day=1)
        for name in names:
            selected_total = self.counter_value(selected_values.get(name, 0))
            seven_day_total = sum(
                self.counter_value(values.get(name, 0))
                for record_day, values in records
                if seven_day_start <= record_day <= selected
            )
            month_total = sum(
                self.counter_value(values.get(name, 0))
                for record_day, values in records
                if month_start <= record_day <= selected
            )
            all_time_total = sum(
                self.counter_value(values.get(name, 0)) for _record_day, values in records
            )
            self.history_tree.insert(
                "", "end", text=name,
                values=(selected_total, seven_day_total, month_total, all_time_total)
            )

        if selected_values:
            self.history_status.config(text=f"Counter totals for {selected.isoformat()}")
        else:
            self.history_status.config(text=f"No counter entries saved for {selected.isoformat()}; showing 0 for that day.")
        if hasattr(self, "history_counter_combo"):
            names = list(dict.fromkeys(str(name) for name in DATA.get("activities", []) if str(name).strip()))
            self.history_counter_combo.configure(values=names)
            if self.history_counter_var.get() not in names and names:
                self.history_counter_var.set(names[0])
            self.draw_history_chart()

    def draw_history_chart(self):
        if not hasattr(self, "history_chart") or not self.history_chart.winfo_exists():
            return
        canvas = self.history_chart
        canvas.delete("all")
        try:
            selected = date.fromisoformat(self.history_date_var.get().strip())
        except ValueError:
            return
        name = self.history_counter_var.get().strip()
        history = DATA.get("counts", {})
        values = [self.counter_value(history.get((selected - timedelta(days=13-i)).isoformat(), {}).get(name, 0))
                  for i in range(14)]
        width = max(canvas.winfo_width(), 480)
        height = 160
        canvas.configure(height=height)
        top, bottom = 14, 128
        max_value = max(values + [1])
        gap = 5
        bar_width = max(8, (width - 32 - gap * 13) / 14)
        canvas.create_line(24, bottom, width-8, bottom, fill=self.theme["border"])
        for idx, value in enumerate(values):
            x0 = 24 + idx * (bar_width + gap)
            bar_height = (bottom - top) * value / max_value if value else 2
            color = self.theme["accent"] if idx == 13 else self.theme["panel2"]
            canvas.create_rectangle(x0, bottom-bar_height, x0+bar_width, bottom, fill=color, outline="")
            canvas.create_text(x0+bar_width/2, 142, text=(selected - timedelta(days=13-idx)).strftime("%d"),
                               fill=self.theme["muted"], font=("Segoe UI", 8))
            if value:
                canvas.create_text(x0+bar_width/2, max(8, bottom-bar_height-9), text=str(value),
                                   fill=self.theme["fg"], font=("Segoe UI", 8))
        totals = {}
        for raw_day, day_values in history.items():
            try:
                parsed = date.fromisoformat(raw_day)
            except (TypeError, ValueError):
                continue
            totals[parsed] = self.counter_value(day_values.get(name, 0))
        best = max(totals.items(), key=lambda item: item[1], default=(None, 0))
        today = date.today()
        cursor = today if totals.get(today, 0) else today - timedelta(days=1)
        streak = 0
        while totals.get(cursor, 0) > 0:
            streak += 1
            cursor -= timedelta(days=1)
        best_text = f"Best day: {best[0].isoformat()} ({best[1]})" if best[0] else "Best day: no saved entries yet"
        self.history_trend_summary.config(text=f"14 days through selected date • Current streak: {streak} days • {best_text}")

    def export_counter_csv(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="Export counter history", defaultextension=".csv",
            filetypes=[("CSV file", "*.csv")], initialfile=f"DailyFit-counters-{date.today().isoformat()}.csv"
        )
        if not path:
            return
        try:
            names = list(dict.fromkeys(
                [str(name) for name in DATA.get("activities", [])] +
                [str(name) for values in DATA.get("counts", {}).values() if isinstance(values, dict) for name in values]
            ))
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["Date", "Counter", "Value", "Unit"])
                for raw_day, values in sorted(DATA.get("counts", {}).items()):
                    if not isinstance(values, dict):
                        continue
                    for name in names:
                        value = self.counter_value(values.get(name, 0))
                        if value:
                            writer.writerow([raw_day, name, value, DATA.get("counter_meta", {}).get(name, {}).get("unit", "")])
            messagebox.showinfo("CSV exported", "The counter history CSV was saved.", parent=self)
        except OSError as exc:
            messagebox.showerror("CSV export failed", str(exc), parent=self)

    def page_tasks(self):
        self.label(self.page_host, "Homework, study plans, exam dates, and small daily goals stay on this computer.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 8))
        tools = tk.Frame(self.page_host, bg=self.theme["bg"])
        tools.pack(fill="x", pady=5)
        self.button(tools, "+ Add task", self.add_task, primary=True).pack(side="left")
        self.button(tools, "Add from template…", self.add_task_from_template).pack(side="left", padx=4)
        self.button(tools, "Start", lambda: self.set_task_status("In progress")).pack(side="left", padx=4)
        self.button(tools, "Complete / reopen", self.toggle_task_done).pack(side="left", padx=4)
        self.task_filter_var = tk.StringVar(value="Open")
        ttk.Combobox(tools, textvariable=self.task_filter_var, values=["All", "Open", "Done", "Archived"],
                     state="readonly", width=9).pack(side="right", padx=4)
        self.task_filter_var.trace_add("write", lambda *_: self.refresh_tasks())
        self.task_search_var = tk.StringVar()
        tk.Entry(tools, textvariable=self.task_search_var, width=24, relief="flat",
                 bg=self.theme["panel"], fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="right", ipady=5)
        self.task_search_var.trace_add("write", lambda *_: self.refresh_tasks())
        task_actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        task_actions.pack(fill="x", pady=2)
        self.button(task_actions, "Add subtask", self.add_subtask).pack(side="left", padx=4)
        self.button(task_actions, "Check subtask", self.toggle_subtask).pack(side="left", padx=4)
        self.button(task_actions, "Advanced details…", self.edit_task_details).pack(side="left", padx=4)
        self.button(task_actions, "Set exam time…", self.set_exam_time).pack(side="left", padx=4)
        self.button(task_actions, "Open local file", self.open_task_file).pack(side="left", padx=4)
        self.button(task_actions, "Snooze selected reminder…", self.snooze_selected_task).pack(side="left", padx=4)
        self.button(task_actions, "Archive / restore", self.archive_task).pack(side="left", padx=4)
        self.button(task_actions, "Delete", self.delete_task).pack(side="left", padx=4)
        extra_task_actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        extra_task_actions.pack(fill="x", pady=(0, 3))
        self.button(extra_task_actions, "Pin / unpin selected", self.toggle_task_pin).pack(side="left", padx=4)
        self.button(extra_task_actions, "Skip next repeat", self.toggle_skip_next_repeat).pack(side="left", padx=4)
        plan_actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        plan_actions.pack(fill="x", pady=(2, 1))
        self.button(plan_actions, "Check time conflicts", self.show_task_conflicts).pack(side="left", padx=4)
        self.button(plan_actions, "Suggest a new date", self.suggest_task_date).pack(side="left", padx=4)
        self.button(plan_actions, "Priority matrix", self.show_priority_matrix).pack(side="left", padx=4)
        self.button(plan_actions, "What-if capacity…", self.preview_task_capacity).pack(side="left", padx=4)
        self.button(plan_actions, "Dependency map", self.show_task_dependency_map).pack(side="left", padx=4)
        self.button(plan_actions, "Manage categories…", self.manage_task_categories).pack(side="left", padx=4)
        self.button(plan_actions, "Set daily capacity…", self.set_task_capacity).pack(side="left", padx=4)
        import_actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        import_actions.pack(fill="x", pady=(3, 1))
        self.button(import_actions, "Import tasks from CSV…", self.import_tasks_csv).pack(side="left", padx=4)
        self.button(import_actions, "Export tasks to CSV…", self.export_tasks_csv).pack(side="left", padx=4)
        self.button(import_actions, "Save current view…", self.save_task_view).pack(side="left", padx=4)
        self.saved_view_var = tk.StringVar()
        self.saved_view_box = ttk.Combobox(import_actions, textvariable=self.saved_view_var,
                                           values=[item.get("name", "") for item in DATA.get("task_views", [])],
                                           state="readonly", width=18)
        self.saved_view_box.pack(side="right", padx=4)
        self.saved_view_box.bind("<<ComboboxSelected>>", lambda _event: self.load_task_view())
        self.task_tree = ttk.Treeview(self.page_host, columns=("title", "due", "subject", "priority", "repeat", "status", "subtasks", "project", "risk"),
                                      show="headings", height=12, selectmode="browse")
        for column, title, width in (("title", "Task", 200), ("due", "Due date", 90), ("subject", "Subject", 90),
                                     ("priority", "Priority", 75), ("repeat", "Repeat", 65), ("status", "Status", 80),
                                     ("subtasks", "Subtasks", 65), ("project", "Project", 80), ("risk", "Risk", 65)):
            self.task_tree.heading(column, text=title)
            self.task_tree.column(column, width=width, anchor="w")
        self.task_tree.pack(fill="both", expand=True, pady=6)
        self.task_summary = self.label(self.page_host, "", 9, self.theme["muted"])
        self.task_summary.pack(anchor="w", pady=3)
        _, planning = self.card(self.page_host)
        self.label(planning, "SMART PLANNING · ESTIMATED WORKLOAD AND DEADLINE RISK", 9,
                   self.theme["muted"], True).pack(anchor="w")
        self.task_planning_label = self.label(planning, "", 9, self.theme["fg"], wraplength=760)
        self.task_planning_label.pack(anchor="w", pady=(4, 2))
        frame, inner = self.card(self.page_host)
        self.label(inner, "TODAY'S GOALS", 9, self.theme["muted"], True).pack(anchor="w")
        self.goals_frame = tk.Frame(inner, bg=self.theme["panel"])
        self.goals_frame.pack(fill="x", pady=4)
        self.button(inner, "+ Add daily goal", self.add_daily_goal).pack(anchor="w")
        _, weekly = self.card(self.page_host)
        self.label(weekly, "WEEKLY GOALS", 9, self.theme["muted"], True).pack(anchor="w")
        self.weekly_goals_frame = tk.Frame(weekly, bg=self.theme["panel"])
        self.weekly_goals_frame.pack(fill="x", pady=4)
        self.button(weekly, "+ Add weekly goal", self.add_weekly_goal).pack(anchor="w")
        self.refresh_tasks()
        self.refresh_daily_goals()
        self.refresh_weekly_goals()

    def page_study(self):
        self.label(self.page_host, "Track subjects, chapters, exam dates and marks on this computer.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 8))
        exam_actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        exam_actions.pack(fill="x", pady=(0, 8))
        self.button(exam_actions, "Add exam countdown", self.add_exam_countdown, primary=True).pack(side="left", padx=(0, 6))
        self.button(exam_actions, "Manage exam countdowns", self.manage_exam_countdowns).pack(side="left")

        _, subject_card = self.card(self.page_host)
        self.label(subject_card, "SUBJECTS", 9, self.theme["muted"], True).pack(anchor="w")
        subject_row = tk.Frame(subject_card, bg=self.theme["panel"])
        subject_row.pack(fill="x", pady=5)
        self.study_subject_name_var = tk.StringVar()
        tk.Entry(subject_row, textvariable=self.study_subject_name_var, width=32,
                 bg=self.theme["panel2"], fg=self.theme["fg"], insertbackground=self.theme["fg"],
                 relief="flat").pack(side="left", ipady=5)
        self.button(subject_row, "+ Add subject", self.add_study_subject, primary=True).pack(side="left", padx=5)
        self.study_subject_list = self.label(subject_card, "", 9, self.theme["muted"])
        self.study_subject_list.pack(anchor="w", pady=(2, 0))

        _, study_schedule_card = self.card(self.page_host)
        self.label(study_schedule_card, "SUBJECT STUDY TIMETABLE", 9, self.theme["muted"], True).pack(anchor="w")
        self.label(study_schedule_card, "Tag a timetable activity with a subject using Timetable → Color / tags / alert…",
                   9, self.theme["muted"], wraplength=700).pack(anchor="w", pady=(2, 5))
        self.study_schedule_list = self.label(study_schedule_card, "", 10, self.theme["fg"], wraplength=700)
        self.study_schedule_list.pack(anchor="w")

        _, chapter_card = self.card(self.page_host)
        self.label(chapter_card, "CHAPTER CHECKLIST", 9, self.theme["muted"], True).pack(anchor="w")
        chapter_form = tk.Frame(chapter_card, bg=self.theme["panel"])
        chapter_form.pack(fill="x", pady=5)
        self.chapter_subject_var = tk.StringVar()
        self.chapter_subject_box = ttk.Combobox(chapter_form, textvariable=self.chapter_subject_var,
                                                state="readonly", width=18)
        self.chapter_subject_box.pack(side="left", padx=(0, 5))
        self.chapter_title_var = tk.StringVar()
        tk.Entry(chapter_form, textvariable=self.chapter_title_var, width=36,
                 bg=self.theme["panel2"], fg=self.theme["fg"], insertbackground=self.theme["fg"],
                 relief="flat").pack(side="left", ipady=5)
        self.button(chapter_form, "+ Add chapter", self.add_study_chapter).pack(side="left", padx=5)
        self.study_chapter_tree = ttk.Treeview(chapter_card, columns=("subject", "chapter", "status"),
                                               show="headings", height=6, selectmode="browse")
        for column, title, width in (("subject", "Subject", 150), ("chapter", "Chapter / topic", 360),
                                     ("status", "Progress", 100)):
            self.study_chapter_tree.heading(column, text=title)
            self.study_chapter_tree.column(column, width=width, anchor="w")
        self.study_chapter_tree.pack(fill="x", pady=5)
        chapter_actions = tk.Frame(chapter_card, bg=self.theme["panel"])
        chapter_actions.pack(fill="x")
        self.button(chapter_actions, "Mark done / reopen", self.toggle_study_chapter).pack(side="left")
        self.button(chapter_actions, "Remove selected", self.delete_study_chapter).pack(side="left", padx=5)
        self.chapter_progress_label = self.label(chapter_card, "", 9, self.theme["muted"])
        self.chapter_progress_label.pack(anchor="w", pady=(4, 0))

        _, exam_card = self.card(self.page_host)
        self.label(exam_card, "EXAMS AND MARKS", 9, self.theme["muted"], True).pack(anchor="w")
        exam_form = tk.Frame(exam_card, bg=self.theme["panel"])
        exam_form.pack(fill="x", pady=5)
        self.exam_title_var = tk.StringVar()
        self.exam_subject_var = tk.StringVar()
        self.exam_date_var = tk.StringVar(value=date.today().isoformat())
        self.exam_score_var = tk.StringVar()
        self.exam_max_var = tk.StringVar(value="100")
        for var, width, hint in ((self.exam_title_var, 18, "Exam"), (self.exam_subject_var, 14, "Subject"),
                                 (self.exam_date_var, 12, "YYYY-MM-DD"), (self.exam_score_var, 7, "Mark"),
                                 (self.exam_max_var, 7, "Out of")):
            entry = tk.Entry(exam_form, textvariable=var, width=width, bg=self.theme["panel2"],
                             fg=self.theme["fg"], insertbackground=self.theme["fg"], relief="flat")
            entry.pack(side="left", padx=(0, 5), ipady=5)
            self.add_tooltip(entry, hint)
        self.button(exam_form, "+ Save mark", self.add_exam_result, primary=True).pack(side="left")
        self.exam_tree = ttk.Treeview(exam_card, columns=("date", "exam", "subject", "mark"),
                                      show="headings", height=5, selectmode="browse")
        for column, title, width in (("date", "Date", 110), ("exam", "Exam", 210),
                                     ("subject", "Subject", 150), ("mark", "Mark", 110)):
            self.exam_tree.heading(column, text=title)
            self.exam_tree.column(column, width=width, anchor="w")
        self.exam_tree.pack(fill="x", pady=5)
        self.button(exam_card, "Remove selected mark", self.delete_exam_result).pack(anchor="w")
        self.button(exam_card, "Compare saved attempts…", self.compare_exam_results).pack(anchor="w", pady=(3, 0))

        _, report_card = self.card(self.page_host)
        self.label(report_card, "STUDY SUMMARY", 9, self.theme["muted"], True).pack(anchor="w")
        self.study_report_label = self.label(report_card, "", 10, self.theme["fg"])
        self.study_report_label.pack(anchor="w", pady=(5, 0))
        self.study_subject_report = self.label(report_card, "", 9, self.theme["muted"], wraplength=700)
        self.study_subject_report.pack(anchor="w", pady=(4, 0))
        self.study_progress_chart = tk.Canvas(report_card, height=24, bg=self.theme["panel"],
                                             highlightthickness=0, takefocus=True)
        self.study_progress_chart.pack(fill="x", pady=(8, 0))
        self.study_progress_chart.bind("<Configure>", lambda _event: self.refresh_study_page(), add="+")
        self.button(report_card, "Set subject weekly study goal…", self.set_subject_study_goal).pack(anchor="w", pady=(6, 0))
        self.button(report_card, "Log completed study time…", self.log_manual_study_session).pack(anchor="w", pady=(3, 0))

        _, review_card = self.card(self.page_host)
        self.label(review_card, "SPACED REVIEW QUEUE", 9, self.theme["muted"], True).pack(anchor="w")
        self.study_review_summary = self.label(review_card, "", 9, self.theme["muted"])
        self.study_review_summary.pack(anchor="w", pady=(2, 3))
        self.study_review_tree = ttk.Treeview(review_card, columns=("subject", "topic", "due", "confidence"),
                                              show="headings", height=5, selectmode="browse")
        for column, title, width in (("subject", "Subject", 120), ("topic", "Topic", 300),
                                     ("due", "Review date", 110), ("confidence", "Confidence", 100)):
            self.study_review_tree.heading(column, text=title)
            self.study_review_tree.column(column, width=width, anchor="w")
        self.study_review_tree.pack(fill="x", pady=4)
        review_actions = tk.Frame(review_card, bg=self.theme["panel"])
        review_actions.pack(fill="x")
        for label, outcome in (("Hard · review tomorrow", "Hard"), ("Okay", "Okay"), ("Easy", "Easy")):
            self.button(review_actions, label, lambda value=outcome: self.rate_study_chapter(value)).pack(side="left", padx=3)
        self.button(review_actions, "Make weak-topic tasks…", self.create_weak_topic_tasks).pack(side="left", padx=(10, 3))

        _, flashcard_card = self.card(self.page_host)
        self.label(flashcard_card, "OFFLINE FLASHCARDS AND QUESTION BANK", 9, self.theme["muted"], True).pack(anchor="w")
        flashcard_tools = tk.Frame(flashcard_card, bg=self.theme["panel"])
        flashcard_tools.pack(fill="x", pady=4)
        self.button(flashcard_tools, "+ Add card", self.add_flashcard, primary=True).pack(side="left", padx=3)
        self.button(flashcard_tools, "Import CSV…", self.import_flashcards).pack(side="left", padx=3)
        self.button(flashcard_tools, "Export CSV…", self.export_flashcards).pack(side="left", padx=3)
        self.flashcard_tree = ttk.Treeview(flashcard_card, columns=("subject", "question", "next_review"),
                                           show="headings", height=6, selectmode="browse")
        for column, title, width in (("subject", "Subject", 130), ("question", "Question", 430),
                                     ("next_review", "Review", 110)):
            self.flashcard_tree.heading(column, text=title)
            self.flashcard_tree.column(column, width=width, anchor="w")
        self.flashcard_tree.pack(fill="x", pady=4)
        self.flashcard_answer = self.label(flashcard_card, "Select a card and reveal its answer.", 10,
                                           self.theme["fg"], wraplength=700, bg=self.theme["panel"])
        self.flashcard_answer.pack(anchor="w", pady=4)
        card_actions = tk.Frame(flashcard_card, bg=self.theme["panel"])
        card_actions.pack(fill="x")
        self.button(card_actions, "Show answer", self.show_flashcard_answer).pack(side="left", padx=3)
        for label, outcome in (("Again", "Hard"), ("Got it", "Okay"), ("Easy", "Easy")):
            self.button(card_actions, label, lambda value=outcome: self.rate_flashcard(value)).pack(side="left", padx=3)

        _, resources_card = self.card(self.page_host)
        self.label(resources_card, "LOCAL STUDY RESOURCES", 9, self.theme["muted"], True).pack(anchor="w")
        self.study_resource_list = tk.Listbox(resources_card, height=4, exportselection=False,
                                              bg=self.theme["panel2"], fg=self.theme["fg"], relief="flat")
        self.study_resource_list.pack(fill="x", pady=4)
        resource_actions = tk.Frame(resources_card, bg=self.theme["panel"])
        resource_actions.pack(fill="x")
        self.button(resource_actions, "Add local resource…", self.add_study_resource).pack(side="left", padx=3)
        self.button(resource_actions, "Open selected", self.open_study_resource).pack(side="left", padx=3)
        self.button(resource_actions, "Remove selected", self.remove_study_resource).pack(side="left", padx=3)
        self.refresh_study_page()

    def add_study_subject(self):
        name = self.study_subject_name_var.get().strip()[:40]
        if not name:
            messagebox.showerror("Subject", "Enter a subject name first.", parent=self)
            return
        subjects = DATA.setdefault("study_subjects", [])
        if any(str(item).casefold() == name.casefold() for item in subjects):
            messagebox.showinfo("Subject", "That subject is already on your list.", parent=self)
            return
        subjects.append(name)
        self.study_subject_name_var.set("")
        save_data()
        self.refresh_study_page()

    def add_study_chapter(self):
        subject = self.chapter_subject_var.get().strip()
        title = self.chapter_title_var.get().strip()[:120]
        if not subject:
            messagebox.showerror("Chapter", "Add and select a subject first.", parent=self)
            return
        if not title:
            messagebox.showerror("Chapter", "Enter a chapter or topic name.", parent=self)
            return
        DATA.setdefault("study_chapters", []).append({
            "id": str(time.time_ns()), "subject": subject, "title": title, "done": False,
            "difficulty": "Medium", "confidence": 3, "review_interval": 1,
            "next_review": (date.today() + timedelta(days=1)).isoformat(),
        })
        self.chapter_title_var.set("")
        save_data()
        self.refresh_study_page()

    def selected_study_chapter(self):
        selected = self.study_chapter_tree.selection() if hasattr(self, "study_chapter_tree") else ()
        if not selected:
            return None
        row = self.study_chapter_tree.item(selected[0], "values")
        return next((item for item in DATA.get("study_chapters", [])
                     if item.get("id") == selected[0] or (item.get("subject"), item.get("title")) == tuple(row[:2])), None)

    def toggle_study_chapter(self):
        chapter = self.selected_study_chapter()
        if not chapter:
            messagebox.showinfo("Chapter checklist", "Select a chapter first.", parent=self)
            return
        chapter["done"] = not bool(chapter.get("done"))
        if chapter["done"] and not chapter.get("next_review"):
            chapter["review_interval"] = 1
            chapter["next_review"] = (date.today() + timedelta(days=1)).isoformat()
        save_data()
        self.refresh_study_page()

    def delete_study_chapter(self):
        chapter = self.selected_study_chapter()
        if not chapter:
            messagebox.showinfo("Chapter checklist", "Select a chapter first.", parent=self)
            return
        DATA["study_chapters"].remove(chapter)
        save_data()
        self.refresh_study_page()

    def add_exam_result(self):
        title = self.exam_title_var.get().strip()[:80]
        subject = self.exam_subject_var.get().strip()[:40]
        exam_day = self.exam_date_var.get().strip()
        if not title or not subject:
            messagebox.showerror("Exam marks", "Enter the exam name and subject.", parent=self)
            return
        try:
            date.fromisoformat(exam_day)
            score, maximum = parse_mark(self.exam_score_var.get(), self.exam_max_var.get())
        except (ValueError, TypeError):
            messagebox.showerror("Exam marks", "Use a real YYYY-MM-DD date and marks between zero and the maximum.", parent=self)
            return
        DATA.setdefault("exam_results", []).append({
            "id": str(time.time_ns()), "title": title, "subject": subject,
            "date": exam_day, "score": score, "maximum": maximum,
        })
        if not any(str(item).casefold() == subject.casefold() for item in DATA.setdefault("study_subjects", [])):
            DATA["study_subjects"].append(subject)
        self.exam_title_var.set("")
        self.exam_score_var.set("")
        save_data()
        self.refresh_study_page()

    def delete_exam_result(self):
        selected = self.exam_tree.selection() if hasattr(self, "exam_tree") else ()
        if not selected:
            messagebox.showinfo("Exam marks", "Select a saved mark first.", parent=self)
            return
        result = next((item for item in DATA.get("exam_results", []) if item.get("id") == selected[0]), None)
        if result:
            DATA["exam_results"].remove(result)
            save_data()
            self.refresh_study_page()

    def compare_exam_results(self):
        groups = {}
        for item in DATA.get("exam_results", []):
            if not isinstance(item, dict):
                continue
            try:
                maximum = float(item.get("maximum", 0))
                score = float(item.get("score", 0))
                if maximum <= 0:
                    continue
                percent = max(0.0, min(100.0, score / maximum * 100))
            except (TypeError, ValueError, ZeroDivisionError):
                continue
            groups.setdefault(str(item.get("subject") or "General"), []).append((str(item.get("date", "")), item, percent, score, maximum))
        lines = []
        for subject in sorted(groups, key=str.casefold):
            attempts = sorted(groups[subject], key=lambda row: row[0])
            lines.append(subject)
            for day, item, percent, score, maximum in attempts:
                lines.append(f"  {day} · {item.get('title', 'Exam')}: {score:g}/{maximum:g} ({percent:.0f}%)")
            if len(attempts) > 1:
                change = attempts[-1][2] - attempts[0][2]
                lines.append(f"  Change across saved attempts: {change:+.0f} percentage points")
        if not lines:
            lines = ["Add exam marks to compare saved attempts by subject."]
        window = tk.Toplevel(self)
        window.title("Compare exam attempts")
        window.geometry("560x420")
        window.configure(bg=self.theme["bg"])
        text = tk.Text(window, wrap="word", bg=self.theme["panel"], fg=self.theme["fg"],
                       relief="flat", padx=14, pady=12)
        text.pack(fill="both", expand=True, padx=14, pady=14)
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")
        self.button(window, "Close", window.destroy).pack(anchor="e", padx=14, pady=(0, 12))

    def log_manual_study_session(self):
        subjects = DATA.get("study_subjects", [])
        subject = simpledialog.askstring("Completed study time", "Subject:",
                                         initialvalue=subjects[0] if subjects else "General", parent=self)
        if subject is None or not subject.strip():
            return
        minutes = simpledialog.askinteger("Completed study time", "Minutes completed (1–600):",
                                          minvalue=1, maxvalue=600, parent=self)
        if minutes is None:
            return
        raw_day = simpledialog.askstring("Session date", "Date (YYYY-MM-DD):",
                                         initialvalue=date.today().isoformat(), parent=self)
        if raw_day is None:
            return
        try:
            session_day = date.fromisoformat(raw_day.strip()).isoformat()
            if date.fromisoformat(session_day) > date.today():
                raise ValueError
        except ValueError:
            messagebox.showerror("Session date", "Enter a real date as YYYY-MM-DD, today or earlier.", parent=self)
            return
        note = simpledialog.askstring("Session note", "Optional note (leave blank if you want):", parent=self)
        if note is None:
            return
        record = {"minutes": minutes, "subject": subject.strip()[:40], "manual": True,
                  "completed": True, "completed_at": datetime.now().isoformat(timespec="minutes"),
                  "note": note.strip()[:300]}
        DATA.setdefault("focus_sessions", {}).setdefault(session_day, []).append(record)
        if not any(str(item).casefold() == subject.strip().casefold() for item in subjects):
            DATA.setdefault("study_subjects", []).append(subject.strip()[:40])
        save_data()
        self.refresh_study_page()
        self.refresh_focus_summary()
        messagebox.showinfo("Study session logged", f"Saved {minutes} minutes for {subject.strip()} on {session_day}.", parent=self)

    def refresh_study_page(self):
        if not hasattr(self, "study_chapter_tree") or not self.study_chapter_tree.winfo_exists():
            return
        subjects = DATA.get("study_subjects", [])
        self.chapter_subject_box.configure(values=subjects)
        if self.chapter_subject_var.get() not in subjects:
            self.chapter_subject_var.set(subjects[0] if subjects else "")
        self.study_subject_list.config(text=("Subjects: " + ", ".join(subjects)) if subjects else "Add your subjects to organize study topics.")
        subject_rows = []
        schedules = [DATA.get(key, []) for key in ("weekday_schedule", "home_schedule", "weekend_schedule", "holiday_schedule")]
        schedules.extend(DATA.get("weekday_schedule_overrides", {}).values())
        known_subjects = {str(item).casefold() for item in subjects}
        for rows in schedules:
            if not isinstance(rows, list):
                continue
            try:
                parsed = parse_schedule(rows, include_duration=True)
            except ValueError:
                continue
            for clock, activity, _duration in parsed:
                meta = DATA.get("schedule_item_meta", {}).get(activity, {})
                subject = str(meta.get("subject", "")).strip()
                if subject and subject.casefold() in known_subjects:
                    subject_rows.append(f"{subject} · {self.display_clock(clock)} — {activity}")
        unique_rows = list(dict.fromkeys(subject_rows))
        self.study_schedule_list.config(text="\n".join(unique_rows[:16]) if unique_rows else "No subject-linked study blocks yet.")
        for tree in (self.study_chapter_tree, self.exam_tree):
            for row in tree.get_children():
                tree.delete(row)
        chapters = DATA.get("study_chapters", [])
        for index, chapter in enumerate(chapters):
            if isinstance(chapter, dict):
                iid = str(chapter.get("id") or f"chapter-{index}")
                self.study_chapter_tree.insert("", "end", iid=iid,
                    values=(chapter.get("subject", ""), chapter.get("title", ""), "Done" if chapter.get("done") else "To do"))
        done, total = chapter_progress(chapters)
        if DATA.get("statistics_enabled", True):
            self.chapter_progress_label.config(text=f"{done} of {total} chapters complete")
        else:
            self.chapter_progress_label.config(text="Progress summaries are hidden in Settings; your chapter records are saved.")
        exams = sorted(DATA.get("exam_results", []), key=lambda item: str(item.get("date", "")), reverse=True)
        for index, exam in enumerate(exams):
            if isinstance(exam, dict):
                iid = str(exam.get("id") or f"exam-{index}")
                self.exam_tree.insert("", "end", iid=iid, values=(exam.get("date", ""), exam.get("title", ""),
                    exam.get("subject", ""), f"{exam.get('score', 0):g} / {exam.get('maximum', 0):g}"))
        totals = study_totals(DATA.get("focus_sessions", {}))
        study_target = self.counter_value(DATA.get("daily_study_limit_minutes", 0))
        if DATA.get("statistics_enabled", True):
            report_text = f"Today: {totals['today']} min   •   Last 7 days: {totals['week']} min   •   This month: {totals['month']} min"
            if study_target:
                report_text += f"   •   Today's guide: {totals['today']}/{study_target} min"
        else:
            report_text = "Progress summaries are hidden in Settings."
            if study_target:
                report_text += f" Today's guide: {totals['today']}/{study_target} min."
        self.study_report_label.config(text=report_text)
        by_subject = subject_totals(DATA.get("focus_sessions", {}))
        chapter_parts = []
        for subject in subjects:
            subject_done, subject_total = chapter_progress(chapters, subject)
            if subject_total:
                chapter_parts.append(f"{subject}: {subject_done}/{subject_total} chapters")
        study_parts = [f"{name}: {minutes} min" for name, minutes in sorted(by_subject.items(), key=lambda pair: pair[0].casefold())]
        mark_parts = []
        for subject in subjects:
            marks = [item for item in exams if item.get("subject") == subject and item.get("maximum", 0)]
            if marks:
                avg = sum(float(item.get("score", 0)) / float(item["maximum"]) for item in marks) / len(marks) * 100
                mark_parts.append(f"{subject}: {avg:.0f}% average")
        report = chapter_parts + study_parts + mark_parts
        self.study_subject_report.config(text=("   •   ".join(report) if report else "Your subject progress will appear here as you add chapters, sessions, and marks.")
                                         if DATA.get("statistics_enabled", True) else "Chapter, study-time, and mark summaries are hidden in Settings.")
        weekly_targets = DATA.get("study_weekly_goals", {})
        week_subjects = subject_totals(DATA.get("focus_sessions", {}), date.today() - timedelta(days=6), date.today())
        goal_parts = [f"{subject}: {week_subjects.get(subject, 0)}/{minutes} min this week"
                      for subject, minutes in weekly_targets.items() if subject in subjects and int(minutes or 0) > 0]
        self.study_report_label.config(text=self.study_report_label.cget("text") +
                                       (("   •   Goals: " + "; ".join(goal_parts)) if goal_parts else ""))
        self.draw_subject_progress(chapters, subjects)
        self.refresh_study_review_queue()
        self.refresh_flashcards()
        self.refresh_study_resources()

    def draw_subject_progress(self, chapters, subjects):
        """Draw a small accessible chapter-completion chart without extra packages."""
        canvas = getattr(self, "study_progress_chart", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        if not DATA.get("statistics_enabled", True):
            canvas.configure(height=28)
            canvas.create_text(4, 14, text="Progress chart is hidden in Settings.", anchor="w",
                               fill=self.theme["muted"], font=("Segoe UI", 9))
            return
        values = [(subject, *chapter_progress(chapters, subject)) for subject in subjects]
        values = [(name, done, total) for name, done, total in values if total]
        if not values:
            canvas.configure(height=28)
            canvas.create_text(4, 14, text="Add chapter checklists to see subject progress.", anchor="w",
                               fill=self.theme["muted"], font=("Segoe UI", 9))
            return
        row_height = 25
        canvas.configure(height=min(250, len(values) * row_height + 4), scrollregion=(0, 0, 700, len(values) * row_height + 4))
        width = max(240, canvas.winfo_width())
        for index, (name, done, total) in enumerate(values[:9]):
            y = 14 + index * row_height
            canvas.create_text(4, y, text=str(name)[:18], anchor="w", fill=self.theme["fg"], font=("Segoe UI", 9))
            left, right = min(175, width * .34), max(min(175, width * .34) + 1, width - 75)
            canvas.create_rectangle(left, y - 6, right, y + 6, outline=self.theme["border"], fill=self.theme["panel2"])
            canvas.create_rectangle(left, y - 6, left + (right-left) * done / total, y + 6,
                                    outline="", fill=self.theme["accent"])
            canvas.create_text(width - 8, y, text=f"{done}/{total}", anchor="e", fill=self.theme["muted"], font=("Segoe UI", 9))

    def set_subject_study_goal(self):
        subjects = DATA.get("study_subjects", [])
        if not subjects:
            messagebox.showinfo("Study goal", "Add a subject first.", parent=self)
            return
        subject = simpledialog.askstring("Subject study goal", "Subject name:\n" + ", ".join(subjects),
                                         initialvalue=subjects[0], parent=self)
        if not subject:
            return
        subject = next((item for item in subjects if item.casefold() == subject.strip().casefold()), None)
        if not subject:
            messagebox.showerror("Study goal", "Choose a subject already in your list.", parent=self)
            return
        minutes = simpledialog.askinteger("Weekly study goal", "Target minutes per week (0 removes the goal):",
                                          minvalue=0, maxvalue=6000, parent=self)
        if minutes is None:
            return
        goals = DATA.setdefault("study_weekly_goals", {})
        if minutes == 0:
            goals.pop(subject, None)
        else:
            goals[subject] = minutes
        save_data()
        self.refresh_study_page()

    def refresh_study_review_queue(self):
        tree = getattr(self, "study_review_tree", None)
        if tree is None or not tree.winfo_exists():
            return
        for row in tree.get_children():
            tree.delete(row)
        due = due_reviews(DATA.get("study_chapters", []))
        for chapter in due:
            confidence = chapter.get("confidence", "—")
            tree.insert("", "end", iid=str(chapter.get("id") or time.time_ns()),
                        values=(chapter.get("subject", ""), chapter.get("title", ""),
                                chapter.get("next_review", ""), confidence))
        if due:
            self.study_review_summary.config(text=f"{len(due)} topic(s) are due for a local review. Rate how well you remembered each topic to space the next review.")
        else:
            self.study_review_summary.config(text="No topics are due today. New chapters enter the review queue tomorrow.")

    def rate_study_chapter(self, outcome):
        selected = self.study_review_tree.selection() if hasattr(self, "study_review_tree") else ()
        if not selected:
            messagebox.showinfo("Review topic", "Select a due topic first.", parent=self)
            return
        chapter = next((item for item in DATA.get("study_chapters", []) if str(item.get("id")) == selected[0]), None)
        if not chapter:
            return
        try:
            interval = review_interval(outcome, chapter.get("review_interval", 0))
        except ValueError:
            return
        confidence = {"Hard": 2, "Okay": 3, "Easy": 5}.get(outcome, 3)
        chapter.update({"difficulty": "Hard" if outcome == "Hard" else "Easy" if outcome == "Easy" else "Medium",
                        "confidence": confidence, "last_reviewed": date.today().isoformat(),
                        "review_interval": interval,
                        "next_review": (date.today() + timedelta(days=interval)).isoformat()})
        save_data()
        self.refresh_study_review_queue()
        self.refresh_study_page()

    def create_weak_topic_tasks(self):
        tasks = DATA.setdefault("tasks", [])
        existing = {str(task.get("study_chapter_id")) for task in tasks
                    if isinstance(task, dict) and task.get("study_chapter_id")}
        weak = []
        for chapter in DATA.get("study_chapters", []):
            if not isinstance(chapter, dict) or not chapter.get("id"):
                continue
            if str(chapter.get("id")) in existing:
                continue
            try:
                confidence = int(chapter.get("confidence", 3))
            except (TypeError, ValueError):
                confidence = 3
            if confidence <= 2 or str(chapter.get("difficulty", "")).casefold() in {"hard", "difficult"}:
                weak.append(chapter)
        if not weak:
            messagebox.showinfo("Weak-topic plan", "No unplanned weak topics were found. Mark confidence as 1–2 or difficulty as Hard in the spaced-review queue first.", parent=self)
            return
        preview = "Create one review task for each topic below, due tomorrow?\n\n" + "\n".join(
            f"• {item.get('subject', 'General')}: {item.get('title', 'Untitled')}" for item in weak[:12])
        if len(weak) > 12:
            preview += f"\n…plus {len(weak) - 12} more"
        preview += "\n\nThis adds tasks only; it does not change marks or chapter status."
        if not messagebox.askyesno("Weak-topic review plan", preview, parent=self):
            return
        try:
            self.preserve_before_bulk_edit()
        except OSError as exc:
            messagebox.showerror("Review tasks not added", f"DailyFit could not create the safety copy: {exc}", parent=self)
            return
        due = (date.today() + timedelta(days=1)).isoformat()
        for chapter in weak:
            tasks.append({"id": str(time.time_ns()), "title": f"Review: {chapter.get('title', 'Topic')}"[:140],
                          "due": due, "subject": str(chapter.get("subject") or "Study")[:40],
                          "priority": "High", "status": "Pending", "estimate_minutes": 20,
                          "created_at": datetime.now().isoformat(timespec="seconds"),
                          "study_chapter_id": str(chapter.get("id")), "tags": "Weak topic review",
                          "subtasks": [], "repeat": "Never", "repeat_spawned": False})
        save_data()
        messagebox.showinfo("Weak-topic tasks added", f"Added {len(weak)} review task(s), due {due}.", parent=self)
        self.show_page("Tasks")

    def add_flashcard(self):
        question = simpledialog.askstring("New flashcard", "Question:", parent=self)
        if not question or not question.strip():
            return
        answer = simpledialog.askstring("New flashcard", "Answer:", parent=self)
        if not answer or not answer.strip():
            return
        subjects = DATA.get("study_subjects", [])
        subject = simpledialog.askstring("New flashcard", "Subject (optional):", initialvalue=subjects[0] if subjects else "General", parent=self)
        if subject is None:
            return
        DATA.setdefault("flashcards", []).append({
            "id": str(time.time_ns()), "subject": subject.strip()[:40] or "General",
            "question": question.strip()[:500], "answer": answer.strip()[:2000],
            "difficulty": "Medium", "interval_days": 0, "streak": 0,
            "last_reviewed": "", "next_review": date.today().isoformat(),
        })
        save_data()
        self.refresh_flashcards()

    def refresh_flashcards(self):
        tree = getattr(self, "flashcard_tree", None)
        if tree is None or not tree.winfo_exists():
            return
        for row in tree.get_children():
            tree.delete(row)
        cards = sorted((item for item in DATA.get("flashcards", []) if isinstance(item, dict)),
                       key=lambda item: (str(item.get("next_review", "9999")), str(item.get("subject", "")).casefold()))
        for index, card in enumerate(cards):
            due = card.get("next_review") or "Due now"
            tree.insert("", "end", iid=str(card.get("id") or f"card-{index}"),
                        values=(card.get("subject", ""), str(card.get("question", ""))[:100], due))

    def selected_flashcard(self):
        selected = self.flashcard_tree.selection() if hasattr(self, "flashcard_tree") else ()
        if not selected:
            return None
        return next((item for item in DATA.get("flashcards", []) if str(item.get("id")) == selected[0]), None)

    def show_flashcard_answer(self):
        card = self.selected_flashcard()
        if not card:
            messagebox.showinfo("Flashcards", "Select a card first.", parent=self)
            return
        self.flashcard_answer.config(text=card.get("answer", ""))

    def rate_flashcard(self, outcome):
        card = self.selected_flashcard()
        if not card:
            messagebox.showinfo("Flashcards", "Select a card first.", parent=self)
            return
        try:
            interval = review_interval(outcome, card.get("interval_days", 0))
        except ValueError:
            return
        card.update({"interval_days": interval,
                     "streak": 0 if outcome == "Hard" else int(card.get("streak", 0) or 0) + 1,
                     "last_reviewed": date.today().isoformat(),
                     "next_review": (date.today() + timedelta(days=interval)).isoformat()})
        self.flashcard_answer.config(text="Card scheduled for " + card["next_review"] + ".")
        save_data()
        self.refresh_flashcards()

    def import_flashcards(self):
        path = filedialog.askopenfilename(parent=self, title="Import question bank", filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        try:
            cards = parse_flashcards_csv(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Flashcard import failed", str(exc), parent=self)
            return
        preview = f"Import {len(cards)} flashcards? Questions and answers stay on this PC."
        if not messagebox.askyesno("Preview flashcards", preview, parent=self):
            return
        try:
            self.preserve_before_bulk_edit()
        except OSError as exc:
            messagebox.showerror("Flashcards not imported", f"DailyFit could not create the safety copy: {exc}", parent=self)
            return
        for card in cards:
            card.update({"id": str(time.time_ns()) + f"-{len(DATA.get('flashcards', []))}",
                         "interval_days": 0, "streak": 0, "last_reviewed": "",
                         "next_review": date.today().isoformat()})
        DATA.setdefault("flashcards", []).extend(cards)
        save_data()
        self.refresh_flashcards()

    def export_flashcards(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export flashcards", defaultextension=".csv",
                                            filetypes=[("CSV files", "*.csv")], initialfile="DailyFit-flashcards.csv")
        if not path:
            return
        try:
            Path(path).write_text(csv_flashcards(DATA.get("flashcards", [])), encoding="utf-8-sig", newline="")
            messagebox.showinfo("Flashcards exported", "Your question bank was saved as a CSV file.", parent=self)
        except OSError as exc:
            messagebox.showerror("Flashcard export failed", str(exc), parent=self)

    def add_study_resource(self):
        subjects = DATA.get("study_subjects", [])
        subject = simpledialog.askstring("Study resource", "Subject:", initialvalue=subjects[0] if subjects else "General", parent=self)
        if subject is None or not subject.strip():
            return
        title = simpledialog.askstring("Study resource", "Resource name:", parent=self)
        if not title or not title.strip():
            return
        path = filedialog.askopenfilename(parent=self, title="Choose a local study file")
        if not path:
            return
        DATA.setdefault("study_resources", []).append({"id": str(time.time_ns()), "subject": subject.strip()[:40],
            "title": title.strip()[:100], "path": path[:500], "kind": Path(path).suffix.lower()[:12]})
        save_data()
        self.refresh_study_resources()

    def refresh_study_resources(self):
        listing = getattr(self, "study_resource_list", None)
        if listing is None or not listing.winfo_exists():
            return
        listing.delete(0, "end")
        for resource in DATA.get("study_resources", []):
            if isinstance(resource, dict):
                listing.insert("end", f"{resource.get('subject', 'General')} · {resource.get('title', 'Resource')} · {Path(str(resource.get('path', ''))).name}")

    def open_study_resource(self):
        listing = getattr(self, "study_resource_list", None)
        selected = listing.curselection() if listing is not None else ()
        if not selected:
            messagebox.showinfo("Study resource", "Select a resource first.", parent=self)
            return
        resources = [item for item in DATA.get("study_resources", []) if isinstance(item, dict)]
        if selected[0] >= len(resources):
            return
        path = Path(str(resources[selected[0]].get("path", "")))
        if not path.is_file():
            messagebox.showwarning("Resource unavailable", "That local file could not be found. You can remove the stale link and add it again.", parent=self)
            return
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                webbrowser.open(path.resolve().as_uri())
        except OSError as exc:
            messagebox.showerror("Could not open resource", str(exc), parent=self)

    def remove_study_resource(self):
        listing = getattr(self, "study_resource_list", None)
        selected = listing.curselection() if listing is not None else ()
        if not selected:
            return
        resources = DATA.get("study_resources", [])
        if 0 <= selected[0] < len(resources):
            resources.pop(selected[0])
            save_data()
            self.refresh_study_resources()

    def add_task_from_template(self):
        templates = DATA.get("task_templates", [])
        if not templates:
            messagebox.showinfo("Task templates", "No saved templates yet.", parent=self)
            return
        choices = [template.get("title", "Untitled") for template in templates]
        choice = simpledialog.askstring("Task template", "Choose a template by name:\n" + "\n".join(choices),
                                        initialvalue=choices[0], parent=self)
        if choice is None:
            return
        template = next((item for item in templates if item.get("title", "").casefold() == choice.strip().casefold()), None)
        if not template:
            messagebox.showerror("Task template", "Choose a template name shown in the list.", parent=self)
            return
        self.add_task(template)

    def add_task(self, template=None):
        template = template or {}
        title = simpledialog.askstring("New task", "Task or assignment name:",
                                       initialvalue=template.get("title", ""), parent=self)
        if not title or not title.strip():
            return
        due = simpledialog.askstring("Due date", "Due date (YYYY-MM-DD), or leave blank:",
                                     initialvalue="", parent=self)
        if due is None:
            return
        due = due.strip()
        if due:
            try:
                date.fromisoformat(due)
            except ValueError:
                messagebox.showerror("Date format", "Enter a due date as YYYY-MM-DD.", parent=self)
                return
        subject_choices = ", ".join(DATA.get("task_categories", DEFAULTS["task_categories"]))
        subject = simpledialog.askstring("Subject", f"Subject or category (suggestions: {subject_choices}):",
                                         initialvalue=template.get("subject", "General"), parent=self)
        if subject is None:
            return
        priority = simpledialog.askstring("Priority", "Priority: High, Normal, or Low", initialvalue=template.get("priority", "Normal"), parent=self)
        if priority is None:
            return
        priority = priority.strip().title()
        if priority not in {"High", "Normal", "Low"}:
            messagebox.showerror("Priority", "Choose High, Normal, or Low.", parent=self)
            return
        tags = simpledialog.askstring("Task tags", "Tags, separated by commas (optional):", initialvalue="", parent=self)
        if tags is None:
            return
        reminder_time = simpledialog.askstring("Task reminder", "Reminder time on the due date (HH:MM), or leave blank:", initialvalue="", parent=self)
        if reminder_time is None:
            return
        reminder_time = reminder_time.strip()
        if reminder_time:
            try:
                reminder_time = datetime.strptime(reminder_time, "%H:%M").strftime("%H:%M")
            except ValueError:
                messagebox.showerror("Time format", "Use HH:MM, such as 08:30.", parent=self)
                return
        repeat = simpledialog.askstring("Repeat task", "Repeat: Never, Daily, or Weekly", initialvalue="Never", parent=self)
        if repeat is None:
            return
        repeat = repeat.strip().title()
        if repeat not in {"Never", "Daily", "Weekly"}:
            messagebox.showerror("Repeat task", "Choose Never, Daily, or Weekly.", parent=self)
            return
        if repeat != "Never" and not due:
            due = date.today().isoformat()
        exam_time = ""
        if due and subject.strip().casefold() in {"exam", "test"}:
            try:
                initial_exam_time = format_exam_time_12h(template.get("exam_time", "")) if template.get("exam_time") else ""
            except ValueError:
                initial_exam_time = ""
            exam_time = simpledialog.askstring("Exam start time", "Optional local start time in 12-hour format (for example 8:30 AM), or leave blank:",
                                               initialvalue=initial_exam_time, parent=self)
            if exam_time is None:
                return
            exam_time = exam_time.strip()
            if exam_time:
                try:
                    exam_time = parse_exam_time_12h(exam_time)
                except ValueError:
                    messagebox.showerror("Time format", "Use a 12-hour time such as 8:30 AM or 1:15 PM.", parent=self)
                    return
        DATA.setdefault("tasks", []).append({
            "id": str(int(time.time() * 1000)), "title": title.strip()[:140], "due": due,
            "subject": subject.strip()[:40] or "General", "priority": priority,
            "status": "Pending", "subtasks": [], "tags": tags.strip()[:200], "reminder_time": reminder_time,
            "repeat": repeat, "repeat_spawned": False,
            "exam_time": exam_time,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        })
        save_data()
        self.refresh_tasks()

    def selected_task(self):
        if not hasattr(self, "task_tree"):
            return None
        selected = self.task_tree.selection()
        if not selected:
            return None
        task_id = selected[0]
        return next((task for task in DATA.get("tasks", []) if task.get("id") == task_id), None)

    def refresh_tasks(self):
        if not hasattr(self, "task_tree") or not self.task_tree.winfo_exists():
            return
        for row in self.task_tree.get_children():
            self.task_tree.delete(row)
        query = self.task_search_var.get().strip().casefold() if hasattr(self, "task_search_var") else ""
        tasks = sorted(DATA.get("tasks", []), key=lambda t: (not bool(t.get("pinned")), t.get("status") == "Done", t.get("due") or "9999", t.get("priority") != "High", t.get("title", "").casefold()))
        for task in tasks:
            filter_value = self.task_filter_var.get() if hasattr(self, "task_filter_var") else "Open"
            if filter_value == "Archived" and not task.get("archived"):
                continue
            if filter_value != "Archived" and task.get("archived"):
                continue
            if filter_value == "Open" and task.get("status") == "Done":
                continue
            if filter_value == "Done" and task.get("status") != "Done":
                continue
            haystack = " ".join(str(task.get(k, "")) for k in ("title", "subject", "priority", "status", "tags", "project", "milestone")).casefold()
            if query and query not in haystack:
                continue
            due = task.get("due", "")
            try:
                days_left = (date.fromisoformat(due) - date.today()).days if due else None
                if days_left is not None and days_left < 0 and task.get("status") != "Done":
                    due = f"OVERDUE ({abs(days_left)}d)"
                elif days_left is not None and task.get("subject", "").casefold() in {"exam", "test"}:
                    due = "Exam today" if days_left == 0 else f"Exam in {days_left}d"
                    if task.get("exam_time"):
                        try:
                            due += " · " + format_exam_time_12h(task["exam_time"])
                        except ValueError:
                            due += " · " + str(task["exam_time"])
            except ValueError:
                pass
            risk, _score = deadline_risk(task)
            repeat_label = task.get("repeat", "Never") + (" · skip next" if task.get("skip_next_repeat") else "")
            self.task_tree.insert("", "end", iid=task.get("id", str(time.time())),
                                  values=(("📌 " if task.get("pinned") else "") + str(task.get("title", "Untitled")),
                                          due, task.get("subject", "General"), task.get("priority", "Normal"),
                                          repeat_label, task.get("status", "Pending"),
                                          f"{sum(bool(s.get('done')) for s in task.get('subtasks', []))}/{len(task.get('subtasks', []))}",
                                          task.get("project", ""), risk))
        pending = sum(task.get("status") != "Done" for task in tasks)
        completed_on_time, completed_with_due, on_time_rate = completion_rate(tasks)
        age_rows = []
        for task in tasks:
            if task.get("status") == "Done" or task.get("archived") or not task.get("created_at"):
                continue
            try:
                age_rows.append((date.today() - date.fromisoformat(str(task["created_at"])[:10])).days)
            except (ValueError, TypeError):
                continue
        oldest_age = max(age_rows, default=0)
        actual_rows = [task for task in tasks if self.counter_value(task.get("actual_minutes", 0)) > 0]
        actual_total = sum(self.counter_value(task.get("actual_minutes", 0)) for task in actual_rows)
        estimate_total_done = sum(self.counter_value(task.get("estimate_minutes", 0)) for task in actual_rows)
        if DATA.get("statistics_enabled", True):
            summary = (f"{pending} open • {len(tasks)-pending} complete • "
                       f"{completed_on_time}/{completed_with_due} completed tasks on time ({on_time_rate:.0f}%) • "
                       f"Oldest open task: {oldest_age}d • Planned vs logged: {estimate_total_done}/{actual_total} min")
        else:
            summary = f"{pending} open • {len(tasks)-pending} complete • Progress summaries are hidden in Settings."
        self.task_summary.config(text=summary)
        if hasattr(self, "task_planning_label") and self.task_planning_label.winfo_exists():
            if not DATA.get("statistics_enabled", True):
                self.task_planning_label.config(text="Workload and deadline statistics are hidden in Settings.")
                return
            week = workload_by_day(tasks, days=7)
            busiest = max(week, key=lambda row: row["minutes"], default={"date": "", "minutes": 0, "tasks": 0})
            high_risk = [task.get("title", "Untitled") for task in tasks
                         if deadline_risk(task)[1] >= 65]
            estimate_total = sum(row["minutes"] for row in week)
            message = f"Next 7 days: {estimate_total} estimated minutes across due dates. Busiest day: {busiest['date']} ({busiest['minutes']} min, {busiest['tasks']} tasks)."
            capacity = self.counter_value(DATA.get("daily_task_capacity_minutes", 0))
            if capacity:
                message += f" Daily capacity: {capacity} min. " + ("Busiest day is over capacity." if busiest["minutes"] > capacity else "The busiest day is within capacity.")
            if high_risk:
                message += " High-risk deadlines: " + ", ".join(high_risk[:3]) + ("…" if len(high_risk) > 3 else "")
            elif not estimate_total:
                message += " Add estimates and due dates in Advanced details to improve this forecast."
            self.task_planning_label.config(text=message)

    def set_task_status(self, status):
        task = self.selected_task()
        if not task:
            return
        if status == "Done":
            blockers = blocking_dependencies(DATA.get("tasks", []), task)
            if blockers:
                messagebox.showwarning("Task is blocked", "Finish these first:\n• " + "\n• ".join(blockers), parent=self)
                return
            task["completed_at"] = datetime.now().isoformat(timespec="seconds")
        else:
            task.pop("completed_at", None)
        task["status"] = status
        save_data()
        self.refresh_tasks()

    def snooze_selected_task(self):
        task = self.selected_task()
        if not task:
            messagebox.showinfo("Task reminder", "Select a task first.", parent=self)
            return
        task_id = str(task.get("id", ""))
        if not task_id:
            messagebox.showerror("Task reminder", "This task has no saved ID, so it cannot be reminded.", parent=self)
            return
        minutes = simpledialog.askinteger("Task reminder", "Remind me about this task in how many minutes?",
                                          initialvalue=30, minvalue=5, maxvalue=240, parent=self)
        if minutes is None:
            return
        reminder_id = f"task_snooze_{task_id}"
        due_at = datetime.now() + timedelta(minutes=minutes)
        DATA.setdefault("reminder_snoozes", {})[reminder_id] = due_at.isoformat(timespec="seconds")
        self.reminded.discard(reminder_id)
        save_data()
        messagebox.showinfo("Task reminder set", f"DailyFit will remind you in {minutes} minutes. The reminder stays on this computer.", parent=self)

    def toggle_task_pin(self):
        task = self.selected_task()
        if not task:
            messagebox.showinfo("Pin task", "Select a task first.", parent=self)
            return
        task["pinned"] = not bool(task.get("pinned"))
        save_data()
        self.refresh_tasks()

    def toggle_skip_next_repeat(self):
        task = self.selected_task()
        if not task:
            messagebox.showinfo("Repeat exception", "Select a task first.", parent=self)
            return
        if task.get("repeat") not in {"Daily", "Weekly"}:
            messagebox.showinfo("Repeat exception", "Choose a Daily or Weekly repeating task first.", parent=self)
            return
        if task.get("status") == "Done" or task.get("repeat_spawned"):
            messagebox.showinfo("Repeat exception", "Choose the next open occurrence to change its repeat.", parent=self)
            return
        task["skip_next_repeat"] = not bool(task.get("skip_next_repeat"))
        save_data()
        messagebox.showinfo("Repeat exception", "The next repeated occurrence will be skipped." if task["skip_next_repeat"]
                            else "The next repeated occurrence will be kept.", parent=self)
        self.refresh_tasks()

    def toggle_task_done(self):
        task = self.selected_task()
        if not task:
            return
        if task.get("status") == "Done":
            task["status"] = "Pending"
            task.pop("completed_at", None)
        else:
            blockers = blocking_dependencies(DATA.get("tasks", []), task)
            if blockers:
                messagebox.showwarning("Task is blocked", "Finish these first:\n• " + "\n• ".join(blockers), parent=self)
                return
            task["status"] = "Done"
            task["completed_at"] = datetime.now().isoformat(timespec="seconds")
            repeat = task.get("repeat", "Never")
            if repeat in {"Daily", "Weekly"} and not task.get("repeat_spawned"):
                try:
                    due = date.fromisoformat(task.get("due") or date.today().isoformat())
                except ValueError:
                    due = date.today()
                interval = 1 if repeat == "Daily" else 7
                next_due = due + timedelta(days=interval * (2 if task.get("skip_next_repeat") else 1))
                next_task = {**task, "id": str(int(time.time() * 1000)), "due": next_due.isoformat(),
                             "status": "Pending", "repeat_spawned": False,
                             "skip_next_repeat": False,
                             "subtasks": [{**item, "done": False} for item in task.get("subtasks", [])]}
                next_task.pop("completed_at", None)
                next_task["created_at"] = datetime.now().isoformat(timespec="seconds")
                DATA.setdefault("tasks", []).append(next_task)
                task["repeat_spawned"] = True
        save_data()
        self.refresh_tasks()

    def set_exam_time(self):
        task = self.selected_task()
        if not task:
            messagebox.showinfo("Exam countdown", "Select an Exam or Test task first.", parent=self)
            return
        if str(task.get("subject", "")).casefold() not in {"exam", "test"} or not task.get("due"):
            messagebox.showinfo("Exam countdown", "Select a task with subject Exam or Test and a due date.", parent=self)
            return
        try:
            initial_time = format_exam_time_12h(task.get("exam_time", "")) if task.get("exam_time") else ""
        except ValueError:
            initial_time = ""
        value = simpledialog.askstring("Exam start time", "Local exam start time in 12-hour format (such as 8:30 AM), or blank:",
                                       initialvalue=initial_time, parent=self)
        if value is None:
            return
        value = value.strip()
        if value:
            try:
                value = parse_exam_time_12h(value)
            except ValueError:
                messagebox.showerror("Time format", "Use a 12-hour time such as 8:30 AM or 1:15 PM.", parent=self)
                return
        task["exam_time"] = value
        save_data()
        self.refresh_tasks()
        self.show_page("Dashboard")

    def edit_task_details(self):
        task = self.selected_task()
        if not task:
            messagebox.showinfo("Task details", "Select a task first.", parent=self)
            return
        window = tk.Toplevel(self)
        window.title("Advanced task details")
        window.transient(self)
        window.geometry("560x620")
        window.configure(bg=self.theme["bg"])
        self.label(window, "ADVANCED TASK DETAILS", 14, self.theme["accent"], True).pack(anchor="w", padx=18, pady=(16, 8))
        variables = {}
        form = tk.Frame(window, bg=self.theme["bg"])
        form.pack(fill="x", padx=18)
        fields = (("project", "Project / workspace", 80), ("milestone", "Milestone", 80),
                  ("estimate_minutes", "Estimated minutes (0–600)", 4),
                  ("actual_minutes", "Actual minutes (0–600)", 4),
                  ("scheduled_start", "Planned start time (HH:MM)", 5),
                  ("duration_minutes", "Planned duration (minutes)", 4),
                  ("file_link", "Optional local file path", 260))
        for row_index, (key, title, _limit) in enumerate(fields):
            self.label(form, title, 9, self.theme["muted"]).grid(row=row_index, column=0, sticky="w", pady=3)
            variables[key] = tk.StringVar(value=str(task.get(key, "")))
            tk.Entry(form, textvariable=variables[key], width=42, bg=self.theme["panel2"], fg=self.theme["fg"],
                     insertbackground=self.theme["fg"], relief="flat").grid(row=row_index, column=1, sticky="ew", padx=8, pady=3, ipady=4)
        self.label(window, "Depends on (select tasks that must finish first)", 9, self.theme["muted"]).pack(anchor="w", padx=18, pady=(12, 3))
        dependency_box = tk.Listbox(window, selectmode="extended", height=10, exportselection=False,
                                    bg=self.theme["panel2"], fg=self.theme["fg"], relief="flat")
        dependency_box.pack(fill="both", expand=True, padx=18)
        dependency_tasks = [row for row in DATA.get("tasks", []) if row is not task and row.get("id") and not row.get("archived")]
        for index, row in enumerate(dependency_tasks):
            dependency_box.insert("end", f"{row.get('title', 'Untitled')} · {row.get('due') or 'no date'}")
            if str(row.get("id")) in {str(value) for value in task.get("depends_on", [])}:
                dependency_box.selection_set(index)

        def save_details():
            values = {key: variable.get().strip() for key, variable in variables.items()}
            try:
                estimate = int(values["estimate_minutes"] or 0)
                actual = int(values["actual_minutes"] or 0)
                duration = int(values["duration_minutes"] or 0)
                if not 0 <= estimate <= 600 or not 0 <= actual <= 600 or not 0 <= duration <= 1440:
                    raise ValueError
                start_time = values["scheduled_start"]
                if start_time:
                    start_time = datetime.strptime(start_time, "%H:%M").strftime("%H:%M")
            except (ValueError, TypeError, OverflowError):
                messagebox.showerror("Check task details", "Enter whole minutes within the shown limits and a valid HH:MM time.", parent=window)
                return
            selected_ids = [dependency_tasks[index].get("id") for index in dependency_box.curselection()]
            if would_create_dependency_cycle(DATA.get("tasks", []), str(task.get("id")), selected_ids):
                messagebox.showerror("Task dependency", "That selection would create a dependency loop.", parent=window)
                return
            task.update({"project": values["project"][:80], "milestone": values["milestone"][:80],
                         "estimate_minutes": estimate, "actual_minutes": actual,
                         "scheduled_start": start_time, "duration_minutes": duration,
                         "file_link": values["file_link"][:260], "depends_on": selected_ids})
            save_data()
            window.destroy()
            self.refresh_tasks()

        actions = tk.Frame(window, bg=self.theme["bg"])
        actions.pack(fill="x", padx=18, pady=14)
        self.button(actions, "Save details", save_details, primary=True).pack(side="left")
        self.button(actions, "Cancel", window.destroy).pack(side="right")

    def import_tasks_csv(self):
        path = filedialog.askopenfilename(parent=self, title="Import tasks from CSV", filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        try:
            incoming = parse_task_csv(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError) as exc:
            messagebox.showerror("Task import failed", str(exc), parent=self)
            return
        preview = "Import " + str(len(incoming)) + " tasks?\n\n" + "\n".join(item["title"] for item in incoming[:8])
        if len(incoming) > 8:
            preview += "\n…"
        if not messagebox.askyesno("Preview task import", preview, parent=self):
            return
        try:
            self.preserve_before_bulk_edit()
        except OSError as exc:
            messagebox.showerror("Tasks not imported", f"DailyFit could not create the safety copy: {exc}", parent=self)
            return
        for item in incoming:
            item["id"] = str(time.time_ns()) + f"-{len(DATA.get('tasks', []))}"
        DATA.setdefault("tasks", []).extend(incoming)
        save_data()
        self.refresh_tasks()

    def export_tasks_csv(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export tasks", defaultextension=".csv",
                                            filetypes=[("CSV files", "*.csv")], initialfile="DailyFit-tasks.csv")
        if not path:
            return
        try:
            Path(path).write_text(task_csv(DATA.get("tasks", [])), encoding="utf-8-sig", newline="")
            messagebox.showinfo("Tasks exported", "Task titles, dates, priorities, projects, and estimates were saved as CSV.", parent=self)
        except OSError as exc:
            messagebox.showerror("Task export failed", str(exc), parent=self)

    def save_task_view(self):
        name = simpledialog.askstring("Save task view", "Name this view:", parent=self)
        if not name or not name.strip():
            return
        name = name.strip()[:40]
        views = DATA.setdefault("task_views", [])
        saved = next((view for view in views if view.get("name", "").casefold() == name.casefold()), None)
        record = {"name": name, "filter": self.task_filter_var.get(), "query": self.task_search_var.get()[:100]}
        if saved:
            saved.update(record)
        else:
            views.append(record)
        save_data()
        self.saved_view_box.configure(values=[item.get("name", "") for item in views])
        self.saved_view_var.set(name)

    def load_task_view(self):
        name = self.saved_view_var.get()
        view = next((item for item in DATA.get("task_views", []) if item.get("name") == name), None)
        if not view:
            return
        if view.get("filter") in {"All", "Open", "Done", "Archived"}:
            self.task_filter_var.set(view["filter"])
        self.task_search_var.set(str(view.get("query", ""))[:100])

    def set_task_capacity(self):
        current = self.counter_value(DATA.get("daily_task_capacity_minutes", 0))
        value = simpledialog.askinteger("Daily task capacity", "Optional estimated task minutes per day (0 disables the limit):",
                                        initialvalue=current, minvalue=0, maxvalue=1440, parent=self)
        if value is None:
            return
        DATA["daily_task_capacity_minutes"] = value
        save_data()
        self.refresh_tasks()

    def manage_task_categories(self):
        current = ", ".join(DATA.get("task_categories", DEFAULTS["task_categories"]))
        value = simpledialog.askstring("Task categories", "Category suggestions separated by commas:",
                                       initialvalue=current, parent=self)
        if value is None:
            return
        categories = list(dict.fromkeys(part.strip()[:40] for part in value.split(",") if part.strip()))
        if not categories:
            messagebox.showerror("Task categories", "Keep at least one category suggestion.", parent=self)
            return
        DATA["task_categories"] = categories[:30]
        save_data()

    def show_priority_matrix(self):
        groups = priority_matrix(DATA.get("tasks", []))
        details = []
        for title, tasks in groups.items():
            details.append(title + ("\n" + "\n".join(
                f"• {task.get('title', 'Untitled')} · {task.get('due') or 'no due date'}" for task in tasks[:12])
                if tasks else "\n• No tasks"))
        messagebox.showinfo("Task priority matrix", "\n\n".join(details), parent=self)

    def preview_task_capacity(self):
        current = self.counter_value(DATA.get("daily_task_capacity_minutes", 0))
        value = simpledialog.askinteger("What-if task capacity", "Try a daily capacity in minutes. This preview will not save or move tasks:",
                                        initialvalue=current or 120, minvalue=0, maxvalue=1440, parent=self)
        if value is None:
            return
        week = workload_by_day(DATA.get("tasks", []), start=date.today(), days=7)
        if value == 0:
            text = "No capacity limit was applied.\n\n" + "\n".join(
                f"{row['date']}: {row['minutes']} estimated minutes across {row['tasks']} task(s)" for row in week)
        else:
            over = [row for row in week if row["minutes"] > value]
            if over:
                text = (f"With a {value}-minute daily capacity, {len(over)} of the next 7 days would be over capacity.\n\n" +
                        "\n".join(f"{row['date']}: {row['minutes']} / {value} min" for row in over))
            else:
                text = (f"With a {value}-minute daily capacity, all seven days fit.\n\n" +
                        "\n".join(f"{row['date']}: {row['minutes']} / {value} min" for row in week))
        messagebox.showinfo("Capacity preview", text, parent=self)

    def show_task_conflicts(self):
        blocks = [{"date": task.get("due"), "start": task.get("scheduled_start"),
                   "duration_minutes": task.get("duration_minutes", 0), "title": task.get("title", "Untitled")}
                  for task in DATA.get("tasks", []) if isinstance(task, dict) and not task.get("archived")]
        conflicts = schedule_conflicts(blocks)
        if conflicts:
            messagebox.showwarning("Planned time conflicts", "These planned task blocks overlap:\n\n" +
                                   "\n".join(f"• {left} overlaps {right}" for left, right in conflicts[:20]), parent=self)
        else:
            messagebox.showinfo("Planned time conflicts", "No overlaps were found among task blocks with a due date, start time, and duration. Add those in Advanced details to check them.", parent=self)

    def suggest_task_date(self):
        task = self.selected_task()
        if not task:
            messagebox.showinfo("Suggest a date", "Select an open task first.", parent=self)
            return
        if task.get("status") == "Done" or task.get("archived"):
            return
        start = date.today() + timedelta(days=1)
        forecast = workload_by_day(DATA.get("tasks", []), start=start, days=7)
        estimate = self.counter_value(task.get("estimate_minutes", 0))
        capacity = self.counter_value(DATA.get("daily_task_capacity_minutes", 0))
        available = [row for row in forecast if not capacity or row["minutes"] + estimate <= capacity]
        if not available:
            available = forecast
        suggestion = min(available, key=lambda row: (row["minutes"], row["tasks"], row["date"]))
        if messagebox.askyesno("Suggested task date", f"{suggestion['date']} currently has the lightest estimated workload ({suggestion['minutes']} minutes). Move ‘{task.get('title', 'task')}’ to that date?", parent=self):
            task["due"] = suggestion["date"]
            task["repeat_spawned"] = False
            save_data()
            self.refresh_tasks()

    def show_task_dependency_map(self):
        window = tk.Toplevel(self)
        window.title("Task dependency map")
        window.transient(self)
        window.geometry("620x460")
        window.configure(bg=self.theme["bg"])
        self.label(window, "TASK DEPENDENCIES", 13, self.theme["accent"], True).pack(anchor="w", padx=16, pady=(14, 6))
        tree = ttk.Treeview(window, columns=("task", "depends", "state"), show="headings", height=15)
        for column, title, width in (("task", "Task", 250), ("depends", "Must finish first", 250), ("state", "State", 90)):
            tree.heading(column, text=title)
            tree.column(column, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=16, pady=6)
        by_id = {str(item.get("id")): item for item in DATA.get("tasks", []) if isinstance(item, dict) and item.get("id")}
        rows = 0
        for task in DATA.get("tasks", []):
            if not isinstance(task, dict) or task.get("archived"):
                continue
            dependencies = [by_id.get(str(key)) for key in task.get("depends_on", [])]
            dependencies = [item for item in dependencies if item]
            if not dependencies:
                continue
            for dependency in dependencies:
                tree.insert("", "end", values=(task.get("title", "Untitled"), dependency.get("title", "Untitled"),
                                                 dependency.get("status", "Pending")))
                rows += 1
        if not rows:
            tree.insert("", "end", values=("No task dependencies saved yet.", "Use Advanced details…", ""))
        self.button(window, "Close", window.destroy).pack(anchor="e", padx=16, pady=(2, 12))

    def open_task_file(self):
        task = self.selected_task()
        if not task or not task.get("file_link"):
            messagebox.showinfo("Task file", "Select a task and add a local file path in Advanced details… first.", parent=self)
            return
        path = Path(str(task.get("file_link", "")))
        if not path.is_file():
            messagebox.showwarning("Task file unavailable", "The saved local file path does not exist anymore.", parent=self)
            return
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                webbrowser.open(path.resolve().as_uri())
        except OSError as exc:
            messagebox.showerror("Could not open task file", str(exc), parent=self)

    def add_subtask(self):
        task = self.selected_task()
        if not task:
            return
        text = simpledialog.askstring("Add subtask", "Subtask name:", parent=self)
        if not text or not text.strip():
            return
        due = simpledialog.askstring("Subtask due date", "Optional date (YYYY-MM-DD), or leave blank:", parent=self)
        if due is None:
            return
        due = due.strip()
        if due:
            try:
                due = date.fromisoformat(due).isoformat()
            except ValueError:
                messagebox.showerror("Date format", "Use YYYY-MM-DD or leave the date blank.", parent=self)
                return
        task.setdefault("subtasks", []).append({"title": text.strip()[:100], "done": False, "due": due})
        save_data()
        messagebox.showinfo("Subtask saved", f"Added under: {task['title']}", parent=self)

    def toggle_subtask(self):
        task = self.selected_task()
        if not task or not task.get("subtasks"):
            return
        subtask = next((item for item in task["subtasks"] if not item.get("done")), task["subtasks"][0])
        subtask["done"] = not subtask.get("done", False)
        save_data()
        self.refresh_tasks()

    def archive_task(self):
        task = self.selected_task()
        if task:
            task["archived"] = not task.get("archived", False)
            save_data()
            self.refresh_tasks()

    def delete_task(self):
        task = self.selected_task()
        if not task:
            return
        if messagebox.askyesno("Delete task", f"Delete '{task.get('title','this task')}'?", parent=self):
            DATA["tasks"] = [item for item in DATA.get("tasks", []) if item.get("id") != task.get("id")]
            save_data()
            self.refresh_tasks()

    def add_daily_goal(self):
        title = simpledialog.askstring("Daily goal", "What would you like to finish today?", parent=self)
        if not title or not title.strip():
            return
        DATA.setdefault("daily_goals", []).append({
            "id": str(int(time.time() * 1000)), "title": title.strip()[:120],
            "date": date.today().isoformat(), "done": False,
        })
        save_data()
        self.refresh_daily_goals()

    def refresh_daily_goals(self):
        if not hasattr(self, "goals_frame") or not self.goals_frame.winfo_exists():
            return
        for child in self.goals_frame.winfo_children():
            child.destroy()
        goals = [goal for goal in DATA.get("daily_goals", []) if goal.get("date") == date.today().isoformat()]
        for goal in goals:
            var = tk.BooleanVar(value=bool(goal.get("done")))
            cb = tk.Checkbutton(self.goals_frame, text=goal.get("title", "Goal"), variable=var,
                                command=lambda item=goal, value=var: self.toggle_goal(item, value),
                                bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                                activebackground=self.theme["panel"], activeforeground=self.theme["fg"], anchor="w")
            cb.pack(fill="x", anchor="w")

    def toggle_goal(self, goal, value):
        goal["done"] = bool(value.get())
        save_data()

    @staticmethod
    def current_week_key():
        today = date.today()
        monday = today - timedelta(days=today.weekday())
        return monday.isoformat()

    def add_weekly_goal(self):
        title = simpledialog.askstring("Weekly goal", "What would you like to complete this week?", parent=self)
        if not title or not title.strip():
            return
        DATA.setdefault("weekly_goals", []).append({"id": str(int(time.time()*1000)),
                                                       "title": title.strip()[:120],
                                                       "week": self.current_week_key(), "done": False})
        save_data()
        self.refresh_weekly_goals()

    def refresh_weekly_goals(self):
        if not hasattr(self, "weekly_goals_frame") or not self.weekly_goals_frame.winfo_exists():
            return
        for child in self.weekly_goals_frame.winfo_children():
            child.destroy()
        goals = [g for g in DATA.get("weekly_goals", []) if g.get("week") == self.current_week_key()]
        for goal in goals:
            var = tk.BooleanVar(value=bool(goal.get("done")))
            tk.Checkbutton(self.weekly_goals_frame, text=goal.get("title", "Goal"), variable=var,
                           command=lambda item=goal, value=var: self.toggle_goal(item, value),
                           bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                           activebackground=self.theme["panel"], activeforeground=self.theme["fg"], anchor="w").pack(fill="x")
        complete = sum(bool(goal.get("done")) for goal in goals)
        self.label(self.weekly_goals_frame, f"{complete}/{len(goals)} weekly goals complete", 9, self.theme["muted"], bg=self.theme["panel"]).pack(anchor="w")

    def page_habits(self):
        self.label(self.page_host, "Choose your own habits and repeat days. DailyFit only tracks what you choose.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 8))
        bar = tk.Frame(self.page_host, bg=self.theme["bg"])
        bar.pack(fill="x", pady=5)
        self.button(bar, "+ Add habit", self.add_habit, primary=True).pack(side="left")
        self.button(bar, "Pause / resume", self.toggle_habit_pause).pack(side="left", padx=4)
        self.button(bar, "Set weekly target…", self.set_habit_goal).pack(side="left", padx=4)
        self.button(bar, "Set reminder…", self.set_habit_reminder).pack(side="left", padx=4)
        self.button(bar, "Today's note", self.show_habit_note).pack(side="left", padx=4)
        self.button(bar, "Delete", self.delete_habit).pack(side="left", padx=4)
        self.habit_tree = ttk.Treeview(self.page_host, columns=("days", "streak", "week", "target", "state"),
                                       show="headings", height=16, selectmode="browse")
        for column, title, width in (("days", "Repeat days", 180), ("streak", "Current streak", 110),
                                     ("week", "Last 7 days", 110), ("target", "Weekly target", 110),
                                     ("state", "State", 100)):
            self.habit_tree.heading(column, text=title)
            self.habit_tree.column(column, width=width, anchor="w")
        self.habit_tree.pack(fill="both", expand=True, pady=6)
        self.button(self.page_host, "Mark selected habit done today", self.mark_habit_today).pack(anchor="w")
        self.habit_summary = self.label(self.page_host, "", 9, self.theme["muted"])
        self.habit_summary.pack(anchor="w", pady=6)
        self.label(self.page_host, "HABIT HISTORY · LAST 12 WEEKS", 9, self.theme["muted"], True).pack(anchor="w", pady=(8, 2))
        self.habit_heatmap = tk.Canvas(self.page_host, height=112, bg=self.theme["panel"],
                                       highlightthickness=0, takefocus=True)
        self.habit_heatmap.pack(fill="x", pady=(0, 3))
        self.habit_heatmap_summary = self.label(self.page_host, "", 9, self.theme["muted"])
        self.habit_heatmap_summary.pack(anchor="w")
        self.refresh_habits()

    def add_habit(self):
        name = simpledialog.askstring("New habit", "Habit name:", parent=self)
        if not name or not name.strip():
            return
        days_text = simpledialog.askstring("Repeat days", "Days: Mon,Tue,Wed,Thu,Fri,Sat,Sun (or All)",
                                           initialvalue="All", parent=self)
        if days_text is None:
            return
        day_names = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
        raw = days_text.strip().casefold()
        if raw in {"all", "every day", "daily"}:
            days = list(range(7))
        else:
            parts = [part.strip()[:3] for part in raw.split(",")]
            if not parts or any(part not in day_names for part in parts):
                messagebox.showerror("Repeat days", "Use weekday abbreviations separated by commas.", parent=self)
                return
            days = sorted(set(day_names[part] for part in parts))
        DATA.setdefault("habits", []).append({"id": str(int(time.time()*1000)), "name": name.strip()[:80], "days": days, "active": True})
        save_data()
        self.refresh_habits()

    def selected_habit(self):
        selected = self.habit_tree.selection() if hasattr(self, "habit_tree") else []
        return next((h for h in DATA.get("habits", []) if selected and h.get("id") == selected[0]), None)

    def habit_streak(self, habit_id):
        logs = DATA.get("habit_logs", {})
        cursor = date.today()
        total = 0
        if logs.get(cursor.isoformat(), {}).get(habit_id):
            pass
        else:
            cursor -= timedelta(days=1)
        while logs.get(cursor.isoformat(), {}).get(habit_id):
            total += 1
            cursor -= timedelta(days=1)
        return total

    def refresh_habits(self):
        if not hasattr(self, "habit_tree") or not self.habit_tree.winfo_exists():
            return
        for row in self.habit_tree.get_children():
            self.habit_tree.delete(row)
        names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        logs = DATA.setdefault("habit_logs", {})
        for habit in DATA.get("habits", []):
            days = ", ".join(names[d] for d in habit.get("days", range(7)) if isinstance(d, int) and 0 <= d < 7)
            week = sum(bool(logs.get((date.today()-timedelta(days=i)).isoformat(), {}).get(habit.get("id"))) for i in range(7))
            target = int(DATA.get("habit_goals", {}).get(habit.get("id"), 0) or 0)
            self.habit_tree.insert("", "end", iid=habit.get("id", str(time.time())),
                                   values=(days, self.habit_streak(habit.get("id")), f"{week}/7",
                                           f"{week}/{target}" if target else "Not set",
                                           "Active" if habit.get("active", True) else "Paused"))
        active = sum(bool(h.get("active", True)) for h in DATA.get("habits", []))
        self.habit_summary.config(text=f"{active} active habits • progress is a personal record, not a target.")
        self.draw_habit_heatmap()

    def draw_habit_heatmap(self):
        canvas = getattr(self, "habit_heatmap", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        width = max(420, canvas.winfo_width())
        cell = 10
        gap = 3
        start = date.today() - timedelta(days=83)
        logs = DATA.get("habit_logs", {})
        for index in range(84):
            day = start + timedelta(days=index)
            count = sum(bool(value) for value in logs.get(day.isoformat(), {}).values()) if isinstance(logs.get(day.isoformat(), {}), dict) else 0
            column, row = divmod(index, 7)
            x, y = 32 + column * (cell + gap), 12 + row * (cell + gap)
            shade = self.theme["accent"] if count else self.theme["panel2"]
            canvas.create_rectangle(x, y, x + cell, y + cell, fill=shade, outline=self.theme["border"])
        for index, day_name in enumerate(("M", "W", "F")):
            canvas.create_text(10, 17 + (index * 3) * (cell + gap), text=day_name,
                               fill=self.theme["muted"], anchor="w", font=("Segoe UI", 8))
        canvas.configure(scrollregion=(0, 0, max(width, 32 + 12 * (cell + gap)), 100))
        # JSON object keys are not ordered by calendar reliably; count explicitly.
        total = sum(sum(bool(value) for value in logs.get((date.today()-timedelta(days=offset)).isoformat(), {}).values())
                    for offset in range(84) if isinstance(logs.get((date.today()-timedelta(days=offset)).isoformat(), {}), dict))
        self.habit_heatmap_summary.config(text=f"{total} habit check-ins in the last 12 weeks. Each square is one day; highlighted squares contain at least one check-in.")

    def set_habit_goal(self):
        habit = self.selected_habit()
        if not habit:
            messagebox.showinfo("Habit goal", "Select a habit first.", parent=self)
            return
        target = simpledialog.askinteger("Weekly habit target", "How many days per week? (0 removes the target)",
                                         initialvalue=int(DATA.get("habit_goals", {}).get(habit["id"], 0) or 0),
                                         minvalue=0, maxvalue=7, parent=self)
        if target is None:
            return
        goals = DATA.setdefault("habit_goals", {})
        if target:
            goals[habit["id"]] = target
        else:
            goals.pop(habit["id"], None)
        save_data()
        self.refresh_habits()

    def set_habit_reminder(self):
        habit = self.selected_habit()
        if not habit:
            messagebox.showinfo("Habit reminder", "Select a habit first.", parent=self)
            return
        current = DATA.setdefault("habit_reminders", {}).get(habit["id"], "")
        value = simpledialog.askstring("Habit reminder", "Reminder time (HH:MM), or leave blank to turn it off:",
                                       initialvalue=current, parent=self)
        if value is None:
            return
        value = value.strip()
        if value:
            try:
                value = datetime.strptime(value, "%H:%M").strftime("%H:%M")
            except ValueError:
                messagebox.showerror("Time format", "Use HH:MM, such as 17:30.", parent=self)
                return
            DATA["habit_reminders"][habit["id"]] = value
        else:
            DATA["habit_reminders"].pop(habit["id"], None)
        save_data()

    def add_habit_note(self, habit):
        note = simpledialog.askstring("Optional habit note", "Add a short note for today's check-in (optional):", parent=self)
        if note is None or not note.strip():
            return
        record = DATA.setdefault("habit_notes", {}).setdefault(date.today().isoformat(), {})
        record[str(habit["id"])] = note.strip()[:500]
        save_data()

    def show_habit_note(self):
        habit = self.selected_habit()
        if not habit:
            messagebox.showinfo("Habit note", "Select a habit first.", parent=self)
            return
        note = DATA.get("habit_notes", {}).get(date.today().isoformat(), {}).get(str(habit.get("id")), "")
        if not note:
            messagebox.showinfo("Habit note", "There is no note for this habit today.", parent=self)
            return
        messagebox.showinfo(f"Today's note · {habit.get('name', 'Habit')}", note, parent=self)

    def mark_habit_today(self):
        habit = self.selected_habit()
        if not habit:
            return
        today_logs = DATA.setdefault("habit_logs", {}).setdefault(date.today().isoformat(), {})
        today_logs[habit["id"]] = not today_logs.get(habit["id"], False)
        if today_logs[habit["id"]] and messagebox.askyesno("Habit note", "Add an optional note for this check-in?", parent=self):
            self.add_habit_note(habit)
        save_data()
        self.refresh_habits()

    def toggle_habit_pause(self):
        habit = self.selected_habit()
        if habit:
            habit["active"] = not habit.get("active", True)
            save_data()
            self.refresh_habits()

    def delete_habit(self):
        habit = self.selected_habit()
        if habit and messagebox.askyesno("Delete habit", f"Delete '{habit['name']}' and its tracking history?", parent=self):
            DATA["habits"] = [h for h in DATA.get("habits", []) if h.get("id") != habit.get("id")]
            for record in DATA.get("habit_logs", {}).values():
                record.pop(habit.get("id"), None)
            save_data()
            self.refresh_habits()

    def page_trainer(self):
        self.label(self.page_host, "Optional tools only. Set a comfortable pace and stop whenever you want.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 8))
        book = ttk.Notebook(self.page_host)
        book.pack(fill="both", expand=True)
        movement = tk.Frame(book, bg=self.theme["bg"])
        focus = tk.Frame(book, bg=self.theme["bg"])
        checkin = tk.Frame(book, bg=self.theme["bg"])
        sleep = tk.Frame(book, bg=self.theme["bg"])
        book.add(movement, text="Movement & breaks")
        book.add(focus, text="Study focus")
        book.add(checkin, text="Daily check-in")
        book.add(sleep, text="Sleep notes")

        _, inner = self.card(movement)
        self.label(inner, "GENTLE MOVEMENT", 10, self.theme["muted"], True).pack(anchor="w")
        self.label(inner, "This tracker does not set required exercise targets or give medical advice.",
                   10, self.theme["muted"]).pack(anchor="w", pady=5)
        self.exercise_goal_var = tk.StringVar(value=str(DATA.get("exercise_goal", 3)))
        goal_row = tk.Frame(inner, bg=self.theme["panel"])
        goal_row.pack(anchor="w", pady=5)
        self.label(goal_row, "My optional weekly goal:", 10, self.theme["fg"], bg=self.theme["panel"]).pack(side="left")
        tk.Entry(goal_row, textvariable=self.exercise_goal_var, width=5).pack(side="left", padx=6)
        self.button(goal_row, "Save goal", self.save_exercise_goal).pack(side="left")
        self.button(inner, "Record optional movement session", self.record_exercise, primary=True).pack(anchor="w", pady=5)
        self.exercise_summary = self.label(inner, "", 10, self.theme["muted"])
        self.exercise_summary.pack(anchor="w")
        reminder_row = tk.Frame(inner, bg=self.theme["panel"])
        reminder_row.pack(anchor="w", pady=(7, 0))
        self.exercise_reminder_var = tk.BooleanVar(value=bool(DATA.get("exercise_reminder_enabled", False)))
        self.exercise_reminder_time_var = tk.StringVar(value=DATA.get("exercise_reminder_time", "17:00"))
        tk.Checkbutton(reminder_row, text="Optional movement reminder at", variable=self.exercise_reminder_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(side="left")
        tk.Entry(reminder_row, textvariable=self.exercise_reminder_time_var, width=7).pack(side="left", padx=4)
        self.button(reminder_row, "Save", self.save_exercise_reminder).pack(side="left")
        _, rest = self.card(movement)
        self.label(rest, "REST TIMER", 10, self.theme["muted"], True).pack(anchor="w")
        self.rest_minutes_var = tk.StringVar(value=str(DATA.get("rest_length", 1)))
        rest_control = tk.Frame(rest, bg=self.theme["panel"])
        rest_control.pack(anchor="w", pady=3)
        self.label(rest_control, "Rest minutes", 9, self.theme["fg"], bg=self.theme["panel"]).pack(side="left")
        tk.Entry(rest_control, textvariable=self.rest_minutes_var, width=5, relief="flat",
                 bg=self.theme["panel2"], fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=5)
        if not getattr(self, "rest_running", False):
            self.rest_seconds = int(DATA.get("rest_length", 1)) * 60
        self.timer_label = self.label(rest, f"{self.rest_seconds//60:02}:{self.rest_seconds%60:02}", 28, self.theme["fg"], True)
        self.timer_label.pack(anchor="w", pady=6)
        self.button(rest, "Start / reset rest timer", self.start_rest, primary=True).pack(anchor="w")
        if not hasattr(self, "rest_running"):
            self.rest_running = False
        if DATA.get("wellness_enabled", True):
            self.label(movement, "Optional idea: take a short stretch or screen break when you feel like one.",
                       9, self.theme["muted"]).pack(anchor="w", pady=6)

        _, focus_inner = self.card(focus)
        self.label(focus_inner, "STUDY SESSION TIMER", 10, self.theme["muted"], True).pack(anchor="w")
        self.label(focus_inner, "Choose any length that works for you. Breaks are optional.", 9, self.theme["muted"]).pack(anchor="w", pady=4)
        self.focus_minutes_var = tk.StringVar(value=str(DATA.get("focus_length", 25)))
        focus_row = tk.Frame(focus_inner, bg=self.theme["panel"])
        focus_row.pack(anchor="w", pady=5)
        self.label(focus_row, "Minutes", 10, self.theme["fg"], bg=self.theme["panel"]).pack(side="left")
        tk.Entry(focus_row, textvariable=self.focus_minutes_var, width=6).pack(side="left", padx=5)
        self.focus_subject_var = tk.StringVar(value="Unassigned")
        ttk.Combobox(focus_row, textvariable=self.focus_subject_var,
                     values=["Unassigned", *DATA.get("study_subjects", [])],
                     state="readonly", width=18).pack(side="left", padx=5)
        presets = tk.Frame(focus_inner, bg=self.theme["panel"])
        presets.pack(anchor="w", pady=(0, 4))
        self.label(presets, "Quick length:", 9, self.theme["muted"], bg=self.theme["panel"]).pack(side="left", padx=(0, 4))
        for preset in (15, 25, 45, 60):
            self.button(presets, f"{preset} min", lambda value=preset: self.focus_minutes_var.set(str(value))).pack(side="left", padx=2)
        cycle_row = tk.Frame(focus_inner, bg=self.theme["panel"])
        cycle_row.pack(anchor="w", pady=4)
        self.focus_break_var = tk.BooleanVar(value=bool(DATA.get("focus_break_enabled", False)))
        tk.Checkbutton(cycle_row, text="Ask if I want a break when the timer ends",
                       variable=self.focus_break_var, bg=self.theme["panel"], fg=self.theme["fg"],
                       selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                       activeforeground=self.theme["fg"]).pack(side="left")
        self.focus_break_length_var = tk.StringVar(value=str(DATA.get("focus_break_length", 5)))
        tk.Label(cycle_row, text="Break minutes", bg=self.theme["panel"], fg=self.theme["muted"]).pack(side="left", padx=(8, 3))
        tk.Entry(cycle_row, textvariable=self.focus_break_length_var, width=5).pack(side="left")
        self.focus_sound_var = tk.BooleanVar(value=bool(DATA.get("focus_sound_enabled", True)))
        tk.Checkbutton(cycle_row, text="Play a finish sound", variable=self.focus_sound_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(side="left", padx=8)
        self.button(focus_inner, "Save timer options", self.save_focus_options).pack(anchor="w", pady=(1, 4))
        self.focus_label = self.label(focus_inner, "25:00", 30, self.theme["fg"], True)
        self.focus_label.pack(anchor="w", pady=6)
        if self.focus_running:
            self.focus_label.config(text=f"{self.focus_remaining//60:02}:{self.focus_remaining%60:02}")
        focus_actions = tk.Frame(focus_inner, bg=self.theme["panel"])
        focus_actions.pack(anchor="w")
        self.button(focus_actions, "Start / resume", self.start_focus, primary=True).pack(side="left", padx=(0, 4))
        self.button(focus_actions, "Pause", self.pause_focus).pack(side="left", padx=4)
        self.button(focus_actions, "Reset", self.reset_focus).pack(side="left", padx=4)
        self.focus_summary = self.label(focus_inner, "", 9, self.theme["muted"])
        self.focus_summary.pack(anchor="w", pady=5)
        self.refresh_focus_summary()

        _, mood_inner = self.card(checkin)
        self.label(mood_inner, "MOOD CHECK-IN", 10, self.theme["muted"], True).pack(anchor="w")
        self.label(mood_inner, "A private personal note only; it does not diagnose or judge your mood.", 9, self.theme["muted"]).pack(anchor="w", pady=4)
        self.mood_var = tk.StringVar(value=DATA.get("mood_logs", {}).get(day_key(), "Okay"))
        ttk.Combobox(mood_inner, textvariable=self.mood_var, values=["Great", "Good", "Okay", "Low", "Prefer not to say"],
                     state="readonly", width=24).pack(anchor="w", pady=5)
        reflection = DATA.get("reflections", {}).get(day_key(), "")
        self.reflection_box = tk.Text(mood_inner, height=8, wrap="word", bg=self.theme["panel"], fg=self.theme["fg"],
                                      insertbackground=self.theme["fg"], relief="flat", padx=10, pady=8)
        self.reflection_box.pack(fill="both", expand=True, pady=5)
        self.reflection_box.insert("1.0", reflection)
        self.button(mood_inner, "Save private check-in", self.save_checkin, primary=True).pack(anchor="w")

        _, sleep_inner = self.card(sleep)
        self.label(sleep_inner, "SLEEP SCHEDULE NOTE", 10, self.theme["muted"], True).pack(anchor="w")
        self.label(sleep_inner, "Optional time log only; no sleep score or health advice.", 9, self.theme["muted"]).pack(anchor="w", pady=4)
        sleep_row = tk.Frame(sleep_inner, bg=self.theme["panel"])
        sleep_row.pack(anchor="w", pady=5)
        self.sleep_bed_var = tk.StringVar(value="21:30")
        self.sleep_wake_var = tk.StringVar(value="06:30")
        self.label(sleep_row, "Bedtime", 9, self.theme["fg"], bg=self.theme["panel"]).pack(side="left")
        tk.Entry(sleep_row, textvariable=self.sleep_bed_var, width=8).pack(side="left", padx=5)
        self.label(sleep_row, "Wake time", 9, self.theme["fg"], bg=self.theme["panel"]).pack(side="left", padx=(8, 0))
        tk.Entry(sleep_row, textvariable=self.sleep_wake_var, width=8).pack(side="left", padx=5)
        self.button(sleep_inner, "Save today's sleep plan", self.save_sleep_log).pack(anchor="w")
        self.sleep_summary = self.label(sleep_inner, "", 10, self.theme["muted"])
        self.sleep_summary.pack(anchor="w", pady=8)
        self.refresh_wellness_summaries()

    def start_rest(self):
        try:
            minutes = int(self.rest_minutes_var.get())
            if not 1 <= minutes <= 120:
                raise ValueError
        except ValueError:
            messagebox.showerror("Rest timer", "Choose a rest timer from 1 to 120 minutes.", parent=self)
            return
        DATA["rest_length"] = minutes
        save_data()
        self.rest_seconds = minutes * 60
        self.rest_running = True
        self.update_rest_label()

    def reset_rest(self):
        self.rest_running = False
        self.rest_seconds = max(1, int(DATA.get("rest_length", 1))) * 60
        self.update_rest_label()

    def update_rest_label(self):
        if hasattr(self, "timer_label") and self.timer_label.winfo_exists():
            self.timer_label.config(text=f"{self.rest_seconds//60:02}:{self.rest_seconds%60:02}")
        if self.rest_running:
            if self.rest_seconds <= 0:
                self.rest_running = False
                self.show_notification("Rest timer", "Your rest timer is finished.")
                try:
                    import winsound
                    winsound.MessageBeep(winsound.MB_OK)
                except (ImportError, RuntimeError):
                    pass
                return
            self.rest_seconds -= 1
            self.after(1000, self.update_rest_label)

    def start_focus(self):
        if not self.focus_running and self.focus_remaining <= 0:
            try:
                minutes = int(self.focus_minutes_var.get())
                if not 1 <= minutes <= 180:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Timer length", "Choose 1 to 180 minutes.", parent=self)
                return
            DATA["focus_length"] = minutes
            save_data()
            self.focus_remaining = minutes * 60
            self.focus_session_start = datetime.now()
            self.focus_session_subject = getattr(self, "focus_subject_var", tk.StringVar(value="Unassigned")).get().strip() or "Unassigned"
        self.focus_running = True
        self.update_focus_timer()

    def save_focus_options(self):
        try:
            break_length = int(self.focus_break_length_var.get().strip())
            if not 1 <= break_length <= 60:
                raise ValueError
        except (ValueError, TypeError):
            messagebox.showerror("Break length", "Choose a break length from 1 to 60 minutes.", parent=self)
            return
        DATA["focus_break_enabled"] = bool(self.focus_break_var.get())
        DATA["focus_break_length"] = break_length
        DATA["focus_sound_enabled"] = bool(self.focus_sound_var.get())
        save_data()
        messagebox.showinfo("Timer options saved", "Your optional break prompt and finish sound settings are saved.", parent=self)

    def pause_focus(self):
        self.focus_running = False

    def reset_focus(self):
        self.focus_running = False
        self.focus_remaining = 0
        if hasattr(self, "focus_label") and self.focus_label.winfo_exists():
            self.focus_label.config(text=f"{self.focus_minutes_var.get()}:00")

    def update_focus_timer(self):
        if not self.focus_running:
            return
        if self.focus_remaining <= 0:
            self.focus_running = False
            DATA.setdefault("focus_sessions", {}).setdefault(day_key(), []).append(
                {"minutes": max(1, int(self.focus_minutes_var.get())), "completed": True,
                 "subject": getattr(self, "focus_session_subject", "Unassigned"),
                 "started_at": getattr(self, "focus_session_start", datetime.now()).isoformat(timespec="minutes"),
                 "completed_at": datetime.now().isoformat(timespec="minutes")}
            )
            save_data()
            if DATA.get("focus_sound_enabled", True):
                try:
                    import winsound
                    winsound.MessageBeep(winsound.MB_OK)
                except (ImportError, RuntimeError):
                    pass
            if DATA.get("focus_break_enabled", False):
                break_length = max(1, min(60, int(DATA.get("focus_break_length", 5) or 5)))
                if messagebox.askyesno("Study timer finished", f"Your study timer is finished. Start an optional {break_length}-minute rest timer?", parent=self):
                    DATA["rest_length"] = break_length
                    self.rest_minutes_var.set(str(break_length))
                    save_data()
                    self.rest_seconds = break_length * 60
                    self.rest_running = True
                    self.update_rest_label()
                else:
                    self.show_notification("Study timer", "Your timer is finished. You can take a break whenever you want.")
            else:
                self.show_notification("Study timer", "Your timer is finished. You can take a break whenever you want.")
            self.refresh_focus_summary()
            return
        if hasattr(self, "focus_label") and self.focus_label.winfo_exists():
            self.focus_label.config(text=f"{self.focus_remaining//60:02}:{self.focus_remaining%60:02}")
        self.focus_remaining -= 1
        self.after(1000, self.update_focus_timer)

    def report_callback_exception(self, exc, value, tb):
        details = "".join(traceback.format_exception(exc, value, tb))[-6000:]
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            log_path = APP_DIR / "errors.log"
            if log_path.exists() and log_path.stat().st_size > 500_000:
                log_path.replace(APP_DIR / "errors-previous.log")
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"\n[{datetime.now().isoformat(timespec='seconds')}]\n{details}\n")
        except OSError:
            pass
        try:
            messagebox.showerror("DailyFit error", "DailyFit hit a problem while handling that action. Your saved data was not intentionally cleared. A local error log may help with troubleshooting.", parent=self)
        except tk.TclError:
            pass

    def show_update_failure(self):
        marker = APP_DIR / "update_failure.txt"
        try:
            if not marker.exists():
                return
            details = marker.read_text(encoding="utf-8", errors="replace")[:1500]
            marker.unlink(missing_ok=True)
            messagebox.showwarning("Update rolled back", "DailyFit restored the previous app file after the new version failed to start.\n\n" + details, parent=self)
        except OSError:
            messagebox.showwarning("Update rolled back", "DailyFit restored the previous app file after the new version failed to start.", parent=self)

    def refresh_focus_summary(self):
        if not hasattr(self, "focus_summary") or not self.focus_summary.winfo_exists():
            return
        if not DATA.get("statistics_enabled", True):
            target = self.counter_value(DATA.get("daily_study_limit_minutes", 0))
            if target:
                today_total = study_totals(DATA.get("focus_sessions", {}))["today"]
                self.focus_summary.config(text=f"Study summaries are hidden in Settings. Today's optional guide: {today_total}/{target} min.")
            else:
                self.focus_summary.config(text="Study summaries are hidden in Settings.")
            return
        logs = DATA.get("focus_sessions", {})
        today = date.today()
        week_start = today - timedelta(days=6)
        month_start = today.replace(day=1)
        totals = {"today": 0, "week": 0, "month": 0}
        for raw_day, sessions in logs.items():
            try:
                session_day = date.fromisoformat(raw_day)
            except (TypeError, ValueError):
                continue
            minutes = sum(self.counter_value(item.get("minutes", 0)) for item in sessions if isinstance(item, dict))
            if session_day == today:
                totals["today"] += minutes
            if week_start <= session_day <= today:
                totals["week"] += minutes
            if month_start <= session_day <= today:
                totals["month"] += minutes
        target = self.counter_value(DATA.get("daily_study_limit_minutes", 0))
        target_text = f" • optional daily guide {totals['today']}/{target} min" if target else ""
        self.focus_summary.config(text=f"Study time • today {totals['today']} min • last 7 days {totals['week']} min • this month {totals['month']} min{target_text}.")

    def save_checkin(self):
        DATA.setdefault("mood_logs", {})[day_key()] = self.mood_var.get()
        DATA.setdefault("reflections", {})[day_key()] = self.reflection_box.get("1.0", "end").rstrip()
        save_data()
        messagebox.showinfo("Saved", "Your check-in stays in your local app data.", parent=self)

    def save_sleep_log(self):
        try:
            bed = datetime.strptime(self.sleep_bed_var.get().strip(), "%H:%M").strftime("%H:%M")
            wake = datetime.strptime(self.sleep_wake_var.get().strip(), "%H:%M").strftime("%H:%M")
        except ValueError:
            messagebox.showerror("Time format", "Use HH:MM, such as 21:30.", parent=self)
            return
        DATA.setdefault("sleep_logs", {})[day_key()] = {"bed": bed, "wake": wake}
        save_data()
        self.refresh_wellness_summaries()

    def save_exercise_goal(self):
        try:
            goal = int(self.exercise_goal_var.get())
            if not 0 <= goal <= 21:
                raise ValueError
        except ValueError:
            messagebox.showerror("Weekly goal", "Choose a number from 0 to 21 sessions.", parent=self)
            return
        DATA["exercise_goal"] = goal
        save_data()
        self.refresh_wellness_summaries()

    def save_exercise_reminder(self):
        reminder_time = self.exercise_reminder_time_var.get().strip()
        try:
            reminder_time = datetime.strptime(reminder_time, "%H:%M").strftime("%H:%M")
        except ValueError:
            messagebox.showerror("Time format", "Use 24-hour time, such as 17:00.", parent=self)
            return
        DATA["exercise_reminder_enabled"] = bool(self.exercise_reminder_var.get())
        DATA["exercise_reminder_time"] = reminder_time
        save_data()
        messagebox.showinfo("Saved", "Your optional movement reminder was saved.", parent=self)

    def record_exercise(self):
        DATA.setdefault("exercise_sessions", []).append(date.today().isoformat())
        save_data()
        self.refresh_wellness_summaries()

    def refresh_wellness_summaries(self):
        if hasattr(self, "exercise_summary") and self.exercise_summary.winfo_exists():
            week_ago = date.today() - timedelta(days=6)
            count = sum(week_ago <= date.fromisoformat(item) <= date.today()
                        for item in DATA.get("exercise_sessions", []) if self.valid_iso_date(item))
            self.exercise_summary.config(text=f"{count} optional sessions in the last 7 days • personal goal {DATA.get('exercise_goal', 0)}.")
        if hasattr(self, "sleep_summary") and self.sleep_summary.winfo_exists():
            record = DATA.get("sleep_logs", {}).get(day_key())
            week_ago = date.today() - timedelta(days=6)
            logged_days = sum(week_ago <= date.fromisoformat(day) <= date.today()
                              for day in DATA.get("sleep_logs", {}) if self.valid_iso_date(day))
            today_text = f"Today: bed {record['bed']} • wake {record['wake']}" if record else "No sleep plan saved for today."
            self.sleep_summary.config(text=f"{today_text}  •  7-day schedule notes: {logged_days}/7 days")

    @staticmethod
    def valid_iso_date(value):
        try:
            date.fromisoformat(value)
            return True
        except (ValueError, TypeError):
            return False

    def page_notes(self):
        self.label(self.page_host, "Notes are stored locally. Search by title, text, category, or tags.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 8))
        bar = tk.Frame(self.page_host, bg=self.theme["bg"])
        bar.pack(fill="x", pady=4)
        self.notes_search_var = tk.StringVar()
        entry = tk.Entry(bar, textvariable=self.notes_search_var, width=38, relief="flat",
                         bg=self.theme["panel"], fg=self.theme["fg"], insertbackground=self.theme["fg"])
        entry.pack(side="left", ipady=6)
        self.notes_search_var.trace_add("write", lambda *_: self.refresh_notes_list())
        self.button(bar, "+ New note", self.new_note, primary=True).pack(side="left", padx=6)
        self.button(bar, "New from template…", self.new_note_from_template).pack(side="left", padx=3)
        self.button(bar, "Save", self.save_notes).pack(side="left", padx=3)
        self.notes_archived_var = tk.BooleanVar(value=False)
        tk.Checkbutton(bar, text="Show archived", variable=self.notes_archived_var,
                       command=self.refresh_notes_list, bg=self.theme["bg"], fg=self.theme["fg"],
                       selectcolor=self.theme["panel2"], activebackground=self.theme["bg"],
                       activeforeground=self.theme["fg"]).pack(side="right", padx=5)
        note_actions = tk.Frame(self.page_host, bg=self.theme["bg"])
        note_actions.pack(fill="x", pady=2)
        self.button(note_actions, "Pin / unpin", self.toggle_note_pin).pack(side="left", padx=3)
        self.button(note_actions, "Duplicate", self.duplicate_note).pack(side="left", padx=3)
        self.button(note_actions, "Archive / restore", self.archive_note).pack(side="left", padx=3)
        self.button(note_actions, "Export note…", self.export_current_note).pack(side="left", padx=3)
        self.button(note_actions, "Export visible notes…", self.export_visible_notes).pack(side="left", padx=3)
        self.button(note_actions, "Archive visible notes…", self.archive_visible_notes).pack(side="left", padx=3)
        self.button(note_actions, "History / restore…", self.show_note_history).pack(side="left", padx=3)
        self.button(note_actions, "Preview…", self.preview_note).pack(side="left", padx=3)
        body = tk.PanedWindow(self.page_host, orient="horizontal", bg=self.theme["bg"],
                              sashwidth=6, relief="flat")
        body.pack(fill="both", expand=True, pady=5)
        left = tk.Frame(body, bg=self.theme["panel"])
        right = tk.Frame(body, bg=self.theme["bg"])
        body.add(left, minsize=175, width=230)
        body.add(right, minsize=380)
        self.notes_list = tk.Listbox(left, bg=self.theme["panel"], fg=self.theme["fg"],
                                     selectbackground=self.theme["accent"], relief="flat",
                                     activestyle="none", font=("Segoe UI", 10))
        self.notes_list.pack(fill="both", expand=True, padx=4, pady=4)
        self.notes_list.bind("<<ListboxSelect>>", self.select_note)
        self.note_ids = []
        self.note_title_var = tk.StringVar()
        self.note_category_var = tk.StringVar(value="General")
        self.note_tags_var = tk.StringVar()
        self.note_date_var = tk.StringVar(value=date.today().isoformat())
        self.note_due_var = tk.StringVar()
        for caption, variable in (("Title", self.note_title_var), ("Category", self.note_category_var),
                                  ("Tags (comma separated)", self.note_tags_var),
                                  ("Date (YYYY-MM-DD)", self.note_date_var),
                                  ("Due date (YYYY-MM-DD, optional)", self.note_due_var)):
            variable.trace_add("write", self.mark_note_metadata_dirty)
            self.label(right, caption, 9, self.theme["muted"], True, bg=self.theme["bg"]).pack(anchor="w", pady=(5, 1))
            tk.Entry(right, textvariable=variable, relief="flat", bg=self.theme["panel"],
                     fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(fill="x", ipady=5)
        self.notes_box = tk.Text(right, wrap="word", bg=self.theme["panel"], fg=self.theme["fg"],
                                 insertbackground=self.theme["fg"], relief="flat", padx=12, pady=10,
                                 font=("Segoe UI", 11))
        self.notes_box.pack(fill="both", expand=True, pady=(7, 0))
        self.notes_box.bind("<<Modified>>", self.mark_notes_dirty)
        self.notes_box.bind("<Control-b>", lambda _e: self.format_note("bold"))
        self.notes_box.bind("<Control-i>", lambda _e: self.format_note("italic"))
        note_status = tk.Frame(right, bg=self.theme["bg"])
        note_status.pack(fill="x", pady=(3, 0))
        self.note_save_state = self.label(note_status, "All changes saved locally.", 9, self.theme["muted"], bg=self.theme["bg"])
        self.note_save_state.pack(side="left")
        self.note_word_count_label = self.label(note_status, "0 words", 9, self.theme["muted"], bg=self.theme["bg"])
        self.note_word_count_label.pack(side="right")
        self.current_note_id = None
        if not DATA.get("notes_entries"):
            self.new_note()
        self.refresh_notes_list()
        if self.note_ids:
            self.notes_list.selection_set(0)
            self.select_note()

    def refresh_notes_list(self):
        if not hasattr(self, "notes_list") or not self.notes_list.winfo_exists():
            return
        query = self.notes_search_var.get().strip().casefold()
        show_archived = bool(self.notes_archived_var.get()) if hasattr(self, "notes_archived_var") else False
        items = sorted((note for note in DATA.get("notes_entries", []) if bool(note.get("archived")) == show_archived),
                       key=lambda n: (not n.get("pinned", False), n.get("created", ""), n.get("title", "").casefold()))
        self.notes_list.delete(0, "end")
        self.note_ids = []
        for note in items:
            haystack = " ".join(str(note.get(key, "")) for key in ("title", "category", "tags", "body")).casefold()
            if query and query not in haystack:
                continue
            due = f" • due {note['due']}" if note.get("due") else ""
            pin = "★ " if note.get("pinned") else ""
            note_date = note.get("date", note.get("created", ""))
            self.notes_list.insert("end", f"{pin}{note.get('title','Untitled')} • {note_date}{due}")
            self.note_ids.append(note.get("id"))

    def current_note(self):
        return next((n for n in DATA.get("notes_entries", []) if n.get("id") == self.current_note_id), None)

    def export_current_note(self):
        note = self.current_note()
        if not note:
            messagebox.showinfo("No note selected", "Choose a note first.", parent=self)
            return
        if self.notes_dirty:
            self.save_notes_silent()
            note = self.current_note()
        title = re.sub(r"[^A-Za-z0-9 _-]", "", note.get("title", "DailyFit note")).strip() or "DailyFit note"
        path = filedialog.asksaveasfilename(parent=self, title="Export note", defaultextension=".md",
                                            filetypes=[("Markdown", "*.md"), ("Text", "*.txt")],
                                            initialfile=f"{title}.md")
        if not path:
            return
        content = f"# {note.get('title', 'Untitled')}\n\n"
        content += f"Category: {note.get('category', 'General')}  \nDate: {note.get('date', '')}  \nTags: {note.get('tags', '')}\n\n"
        content += note.get("body", "")
        try:
            Path(path).write_text(content, encoding="utf-8")
            messagebox.showinfo("Note exported", "The note was exported as a Markdown/text file.", parent=self)
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc), parent=self)

    def select_note(self, _event=None):
        if not hasattr(self, "notes_list"):
            return
        selection = self.notes_list.curselection()
        if not selection or selection[0] >= len(self.note_ids):
            return
        selected_id = self.note_ids[selection[0]]
        if self.notes_dirty and selected_id != self.current_note_id:
            self.save_notes_silent()
        self.current_note_id = selected_id
        note = self.current_note()
        if not note:
            return
        self.note_title_var.set(note.get("title", ""))
        self.note_category_var.set(note.get("category", "General"))
        self.note_tags_var.set(note.get("tags", ""))
        self.note_date_var.set(note.get("date", note.get("created", date.today().isoformat())))
        self.note_due_var.set(note.get("due", ""))
        self.notes_box.delete("1.0", "end")
        self.notes_box.insert("1.0", note.get("body", ""))
        self.notes_box.edit_modified(False)
        self.notes_dirty = False
        self.refresh_note_status()
        if selected_id in self.note_ids:
            idx = self.note_ids.index(selected_id)
            if self.notes_list.curselection() != (idx,):
                self.notes_list.selection_clear(0, "end")
                self.notes_list.selection_set(idx)

    def new_note(self):
        if self.notes_dirty:
            self.save_notes_silent()
        note = {"id": str(int(time.time()*1000)), "title": "Untitled note", "category": "General",
                "tags": "", "due": "", "body": "", "pinned": False,
                "date": date.today().isoformat(), "created": date.today().isoformat(), "archived": False}
        DATA.setdefault("notes_entries", []).append(note)
        self.current_note_id = note["id"]
        save_data()
        if hasattr(self, "notes_list") and self.notes_list.winfo_exists():
            self.refresh_notes_list()
            if self.note_ids and note["id"] in self.note_ids:
                idx = self.note_ids.index(note["id"])
                self.notes_list.selection_clear(0, "end")
                self.notes_list.selection_set(idx)
                self.select_note()

    def new_note_from_template(self):
        templates = {
            "Study notes": ("Study notes", "Study", "study, revision",
                            "Subject:\nChapter / topic:\n\nKey ideas:\n\nQuestions to review:\n"),
            "Daily journal": ("Daily journal", "Journal", "journal",
                              "Today I want to remember:\n\nSomething I learned:\n\nOne small plan for tomorrow:\n"),
            "Weekly reflection": ("Weekly reflection", "Reflection", "weekly",
                                  "A good moment this week:\n\nSomething I learned:\n\nOne thing I want to try next week:\n"),
        }
        choice = simpledialog.askstring("Note template", "Choose: " + ", ".join(templates),
                                        initialvalue="Study notes", parent=self)
        if choice is None:
            return
        template = templates.get(choice.strip())
        if not template:
            messagebox.showerror("Note template", "Choose a template name shown in the prompt.", parent=self)
            return
        self.new_note()
        note = self.current_note()
        if not note:
            return
        note.update({"title": template[0], "category": template[1], "tags": template[2], "body": template[3]})
        self.note_title_var.set(template[0])
        self.note_category_var.set(template[1])
        self.note_tags_var.set(template[2])
        self.notes_box.delete("1.0", "end")
        self.notes_box.insert("1.0", template[3])
        self.save_notes_silent()
        self.notes_box.mark_set("insert", "end")

    def save_notes(self):
        note = self.current_note()
        if note is None:
            return
        due = self.note_due_var.get().strip()
        note_date = self.note_date_var.get().strip()
        try:
            date.fromisoformat(note_date)
        except ValueError:
            messagebox.showerror("Date format", "Enter the note date as YYYY-MM-DD.", parent=self)
            return
        if due:
            try:
                date.fromisoformat(due)
            except ValueError:
                messagebox.showerror("Date format", "Enter a due date as YYYY-MM-DD.", parent=self)
                return
        body = self.notes_box.get("1.0", "end").rstrip()
        if len(body) > 250_000:
            messagebox.showerror("Note is too long", "A note can contain at most 250,000 characters.", parent=self)
            return
        self.record_note_revision(note, body)
        note.update({"title": self.note_title_var.get().strip()[:120] or "Untitled note",
                     "category": self.note_category_var.get().strip()[:40] or "General",
                     "tags": self.note_tags_var.get().strip()[:200], "due": due,
                     "date": note_date, "body": body})
        DATA["notes"] = note["body"]
        save_data()
        self.notes_dirty = False
        self.notes_box.edit_modified(False)
        self.refresh_note_status()
        self.refresh_notes_list()
        messagebox.showinfo("Saved", "Your note has been saved on this computer.", parent=self)

    def toggle_note_pin(self):
        note = self.current_note()
        if note:
            note["pinned"] = not note.get("pinned", False)
            self.save_notes_silent()

    def save_notes_silent(self):
        note = self.current_note()
        if note:
            body = self.notes_box.get("1.0", "end").rstrip()
            self.record_note_revision(note, body)
            note.update({"title": self.note_title_var.get().strip() or note.get("title", "Untitled note"),
                         "category": self.note_category_var.get().strip() or "General",
                         "tags": self.note_tags_var.get().strip(),
                         "date": self.note_date_var.get().strip(),
                         "due": self.note_due_var.get().strip(),
                         "body": body[:250_000]})
            DATA["notes"] = note["body"]
        save_data()
        self.notes_dirty = False
        if hasattr(self, "notes_box") and self.notes_box.winfo_exists():
            self.notes_box.edit_modified(False)
        self.refresh_notes_list()
        self.refresh_note_status()

    def mark_notes_dirty(self, _event=None):
        if hasattr(self, "notes_box") and self.notes_box.edit_modified():
            self.notes_dirty = True
            self.notes_box.edit_modified(False)
            self.refresh_note_status()

    def duplicate_note(self):
        note = self.current_note()
        if not note:
            return
        if self.notes_dirty:
            self.save_notes_silent()
        clone = {**note, "id": str(int(time.time()*1000)), "title": note.get("title", "Note") + " (copy)",
                 "created": date.today().isoformat(), "pinned": False}
        DATA.setdefault("notes_entries", []).append(clone)
        save_data()
        self.refresh_notes_list()

    def archive_note(self):
        note = self.current_note()
        if not note:
            return
        if self.notes_dirty:
            self.save_notes_silent()
        note["archived"] = not note.get("archived", False)
        save_data()
        self.refresh_notes_list()
        if self.note_ids:
            self.notes_list.selection_set(0)
            self.select_note()
        elif not self.notes_archived_var.get():
            self.new_note()

    def format_note(self, kind):
        try:
            start = self.notes_box.index("sel.first")
            end = self.notes_box.index("sel.last")
            selected = self.notes_box.get(start, end)
        except tk.TclError:
            return "break"
        marker = "**" if kind == "bold" else "*"
        self.notes_box.delete(start, end)
        self.notes_box.insert(start, f"{marker}{selected}{marker}")
        return "break"

    def mark_note_metadata_dirty(self, *_args):
        self.notes_dirty = True
        self.refresh_note_status()

    def refresh_note_status(self):
        if not hasattr(self, "note_word_count_label") or not self.note_word_count_label.winfo_exists():
            return
        try:
            body = self.notes_box.get("1.0", "end").rstrip()
            self.note_word_count_label.config(text=f"{word_count(body)} words · {len(body)} characters")
            self.note_save_state.config(text="Unsaved changes" if self.notes_dirty else "All changes saved locally.",
                                        fg=self.theme["accent"] if self.notes_dirty else self.theme["muted"])
        except tk.TclError:
            pass

    @staticmethod
    def record_note_revision(note, new_body):
        old_body = str(note.get("body", ""))
        if old_body and old_body != new_body:
            history = note.setdefault("history", [])
            if not isinstance(history, list):
                history = note["history"] = []
            history.append({"saved_at": datetime.now().isoformat(timespec="seconds"), "body": old_body[:250_000]})
            note["history"] = history[-20:]

    def preview_note(self):
        note = self.current_note()
        if not note:
            return
        body = self.notes_box.get("1.0", "end").rstrip()
        window = tk.Toplevel(self)
        window.title("Note preview")
        window.transient(self)
        window.geometry("680x520")
        window.configure(bg=self.theme["bg"])
        self.label(window, self.note_title_var.get().strip() or "Untitled note", 16, self.theme["accent"], True).pack(anchor="w", padx=16, pady=(14, 5))
        self.label(window, f"{word_count(body)} words · {len(body)} characters · {self.note_category_var.get()}", 9, self.theme["muted"]).pack(anchor="w", padx=16, pady=(0, 8))
        preview = tk.Text(window, wrap="word", bg=self.theme["panel"], fg=self.theme["fg"], relief="flat", padx=14, pady=10)
        preview.pack(fill="both", expand=True, padx=16, pady=4)
        preview.insert("1.0", body)
        preview.configure(state="disabled")
        self.button(window, "Close", window.destroy).pack(anchor="e", padx=16, pady=12)

    def show_note_history(self):
        note = self.current_note()
        if not note:
            return
        if self.notes_dirty:
            self.save_notes_silent()
            note = self.current_note()
        history = note.get("history", [])
        if not isinstance(history, list) or not history:
            messagebox.showinfo("Note history", "Older saved versions will appear here after you edit and save this note.", parent=self)
            return
        choices = [f"{index+1}. {item.get('saved_at', 'Previous version')} · {word_count(item.get('body', ''))} words"
                   for index, item in enumerate(reversed(history)) if isinstance(item, dict)]
        choice = simpledialog.askinteger("Restore note version", "Choose a previous version number:\n" + "\n".join(choices),
                                         minvalue=1, maxvalue=len(choices), parent=self)
        if choice is None:
            return
        selected = history[-choice]
        if not messagebox.askyesno("Restore note version", "Replace the current editor with this older text? The current saved text will also be kept in history.", parent=self):
            return
        self.record_note_revision(note, self.notes_box.get("1.0", "end").rstrip())
        body = str(selected.get("body", ""))[:250_000]
        self.notes_box.delete("1.0", "end")
        self.notes_box.insert("1.0", body)
        self.notes_dirty = True
        self.refresh_note_status()
        self.save_notes_silent()

    def export_visible_notes(self):
        query = self.notes_search_var.get().strip().casefold()
        show_archived = bool(self.notes_archived_var.get())
        notes = [note for note in DATA.get("notes_entries", [])
                 if bool(note.get("archived")) == show_archived
                 and (not query or query in " ".join(str(note.get(key, "")) for key in ("title", "category", "tags", "body")).casefold())]
        if not notes:
            messagebox.showinfo("Export notes", "No visible notes match the current filter.", parent=self)
            return
        if self.notes_dirty:
            self.save_notes_silent()
        path = filedialog.asksaveasfilename(parent=self, title="Export visible notes", defaultextension=".md",
                                            filetypes=[("Markdown", "*.md"), ("Text", "*.txt")], initialfile="DailyFit-notes.md")
        if not path:
            return
        content = "\n\n---\n\n".join(f"# {note.get('title', 'Untitled')}\n\nCategory: {note.get('category', 'General')} · {note.get('date', '')}\n\n{note.get('body', '')}" for note in notes)
        try:
            Path(path).write_text(content, encoding="utf-8")
            messagebox.showinfo("Notes exported", f"Exported {len(notes)} notes to one local file.", parent=self)
        except OSError as exc:
            messagebox.showerror("Notes export failed", str(exc), parent=self)

    def archive_visible_notes(self):
        query = self.notes_search_var.get().strip().casefold()
        notes = [note for note in DATA.get("notes_entries", []) if not note.get("archived")
                 and (not query or query in " ".join(str(note.get(key, "")) for key in ("title", "category", "tags", "body")).casefold())]
        if not notes or not messagebox.askyesno("Archive visible notes", f"Archive {len(notes)} matching notes? You can restore them later.", parent=self):
            return
        if self.notes_dirty:
            self.save_notes_silent()
        try:
            self.preserve_before_bulk_edit()
        except OSError as exc:
            messagebox.showerror("Notes not archived", f"DailyFit could not create the safety copy: {exc}", parent=self)
            return
        for note in notes:
            note["archived"] = True
        save_data()
        self.refresh_notes_list()
        if self.note_ids:
            self.notes_list.selection_set(0)
            self.select_note()
        else:
            self.current_note_id = None
            self.new_note()

    def refresh_calendar_background(self):
        # Keep the dashboard's holiday decision in sync from bundled offline data.
        if NepaliDate is None or patro_info is None:
            return
        try:
            today_bs = NepaliDate.from_date(date.today())
            month = local_calendar_month(today_bs.year, today_bs.month)
            holidays = [item["ad"] for item in month["days"] if item["holiday"]]
            DATA["api_school_holidays"] = holidays
            save_data()
        except (ValueError, OSError, AttributeError):
            pass

    def page_calendar(self):
        self.label(
            self.page_host,
            "नेपाली पात्रो • Bikram Sambat dates, tithi, festivals and holidays",
            10, self.theme["muted"]
        ).pack(anchor="w", pady=(0, 8))
        self.calendar_status = self.label(
            self.page_host, "नेपाली पात्रो लोड हुँदैछ…", 11, self.theme["accent"], True
        )
        self.calendar_status.pack(anchor="w", pady=3)
        nav = tk.Frame(self.page_host, bg=self.theme["bg"])
        nav.pack(fill="x", pady=4)
        self.button(nav, "◀ अघिल्लो महिना", lambda: self.change_calendar_month(-1)).pack(side="left")
        self.month_title = self.label(nav, "लोड हुँदैछ…", 13, self.theme["fg"], True)
        self.month_title.pack(side="left", padx=14)
        self.button(nav, "अर्को महिना ▶", lambda: self.change_calendar_month(1)).pack(side="left")
        self.button(nav, "Today", self.calendar_today).pack(side="right", padx=4)
        self.calendar_mode_var = tk.StringVar(value=self.calendar_view_mode)
        mode_combo = ttk.Combobox(nav, textvariable=self.calendar_mode_var,
                                  values=["month", "week", "day"], state="readonly", width=8)
        mode_combo.pack(side="right", padx=4)
        mode_combo.bind("<<ComboboxSelected>>", self.change_calendar_view)
        self.button(nav, "Find event", self.search_calendar_events).pack(side="right", padx=4)
        self.button(nav, "Go to BS…", self.goto_bs_month).pack(side="right", padx=4)

        self.calendar_grid = tk.Frame(self.page_host, bg=self.theme["bg"])
        self.calendar_grid.pack(fill="both", expand=True, pady=6)
        self.calendar_cells = tk.Frame(self.calendar_grid, bg=self.theme["bg"])
        self.calendar_cells.pack(fill="both", expand=True)
        self.calendar_weekdays = WEEKDAYS_NE if DATA.get("calendar_language") == "ne" else WEEKDAYS_EN
        self.calendar_cell_frames = {}
        self.calendar_days_by_ad = {}
        self.selected_calendar_ad = None

        row = tk.Frame(self.page_host, bg=self.theme["bg"])
        row.pack(fill="x")
        self.button(
            row, "चयनित दिनलाई स्कूल बिदा बनाउनुहोस्",
            self.add_calendar_closure, primary=True
        ).pack(side="left")
        self.button(row, "आफैं राखेको बिदा हटाउनुहोस्",
                    self.remove_calendar_closure).pack(side="left", padx=8)
        self.button(row, "Set one-time plan", self.set_one_time_plan).pack(side="left", padx=4)
        self.button(row, "Add event", self.add_calendar_event).pack(side="left", padx=4)
        self.button(row, "Edit / delete event", self.manage_calendar_event).pack(side="left", padx=4)
        self.button(row, "Duplicate event", self.duplicate_calendar_event).pack(side="left", padx=4)
        self.button(row, "Export events CSV…", self.export_calendar_events).pack(side="left", padx=4)
        tools_row = tk.Frame(self.page_host, bg=self.theme["bg"])
        tools_row.pack(fill="x", pady=(3, 5))
        self.button(tools_row, "Import / export ICS…", self.calendar_ics_menu).pack(side="left", padx=4)
        self.button(tools_row, "Import school closures CSV…", self.import_school_closures).pack(side="left", padx=4)
        self.button(tools_row, "Upcoming agenda…", self.show_calendar_agenda).pack(side="left", padx=4)
        self.button(tools_row, "Save print view…", self.export_calendar_print_view).pack(side="left", padx=4)
        self.button(tools_row, "Skip this repeated date", self.skip_calendar_occurrence).pack(side="left", padx=4)
        term_row = tk.Frame(self.page_host, bg=self.theme["bg"])
        term_row.pack(fill="x", pady=(0, 4))
        self.button(term_row, "School term dates…", self.set_calendar_term_dates).pack(side="left", padx=4)
        term_start, term_end = DATA.get("calendar_term_start", ""), DATA.get("calendar_term_end", "")
        if term_start and term_end:
            self.label(term_row, f"Current term: {term_start} to {term_end}", 9,
                       self.theme["muted"], bg=self.theme["bg"]).pack(side="left", padx=5)
        tk.Label(tools_row, text="Category", bg=self.theme["bg"], fg=self.theme["muted"]).pack(side="right", padx=(8, 3))
        categories = ["All", *dict.fromkeys([*DATA.get("calendar_categories", []), "Exam",
                      *(str(item.get("category", "Other")) for item in DATA.get("calendar_events", [])
                        if isinstance(item, dict) and item.get("category"))])]
        self.calendar_category_var = tk.StringVar(value="All")
        self.calendar_category_box = ttk.Combobox(tools_row, textvariable=self.calendar_category_var,
                                                  values=categories, state="readonly", width=13)
        self.calendar_category_box.pack(side="right")
        self.calendar_category_box.bind("<<ComboboxSelected>>", lambda _event: self.load_calendar())
        link = tk.Label(
            self.page_host,
            text="Calendar data: NepDate • MIT open source • informational, not official. Tithi and event details cover BS 2077-01-01 through 2084-08-20; BS/AD date conversion covers a wider range.",
            bg=self.theme["bg"], fg=self.theme["accent"], cursor="hand2",
            font=("Segoe UI", 9, "underline"), wraplength=700, justify="left"
        )
        link.pack(anchor="w", pady=(6, 0))
        link.bind("<Button-1>", lambda _e: webbrowser.open("https://github.com/sanamhub/nepdate"))
        self.calendar_upcoming_label = self.label(self.page_host, "", 9, self.theme["muted"], wraplength=700)
        self.calendar_upcoming_label.pack(anchor="w", pady=(3, 8))
        self.load_calendar()

    def set_calendar_term_dates(self):
        start = simpledialog.askstring("School term dates", "Term start (YYYY-MM-DD), or leave blank to clear both dates:",
                                       initialvalue=DATA.get("calendar_term_start", ""), parent=self)
        if start is None:
            return
        start = start.strip()
        if not start:
            DATA["calendar_term_start"] = ""
            DATA["calendar_term_end"] = ""
            save_data()
            self.show_page("Calendar")
            return
        end = simpledialog.askstring("School term dates", "Term end (YYYY-MM-DD):",
                                     initialvalue=DATA.get("calendar_term_end", ""), parent=self)
        if end is None:
            return
        try:
            start_day, end_day = date.fromisoformat(start), date.fromisoformat(end.strip())
            if end_day < start_day:
                raise ValueError
        except ValueError:
            messagebox.showerror("School term dates", "Enter real dates and make sure the end date is on or after the start date.", parent=self)
            return
        DATA["calendar_term_start"], DATA["calendar_term_end"] = start_day.isoformat(), end_day.isoformat()
        save_data()
        self.show_page("Calendar")

    def change_calendar_month(self, offset):
        if self.calendar_bs_year is None or self.calendar_bs_month is None:
            return
        month_index = self.calendar_bs_month - 1 + offset
        self.calendar_bs_year += month_index // 12
        self.calendar_bs_month = month_index % 12 + 1
        DATA["calendar_view_bs"] = {
            "year": self.calendar_bs_year,
            "month": self.calendar_bs_month,
        }
        save_data()
        months = NEPALI_MONTHS_EN if DATA.get("calendar_language") == "en" else NEPALI_MONTHS_NE
        year_text = str(self.calendar_bs_year) if DATA.get("calendar_language") == "en" else self.nepali_digits(self.calendar_bs_year)
        self.month_title.config(text=f"{months[self.calendar_bs_month]} {year_text}")
        self.load_calendar()

    def calendar_today(self):
        if NepaliDate is None:
            return
        today_bs = NepaliDate.from_date(date.today())
        self.calendar_bs_year, self.calendar_bs_month = today_bs.year, today_bs.month
        self.selected_calendar_ad = date.today().isoformat()
        DATA["calendar_view_bs"] = {"year": today_bs.year, "month": today_bs.month}
        save_data()
        self.load_calendar()

    def change_calendar_view(self, _event=None):
        self.calendar_view_mode = self.calendar_mode_var.get()
        DATA["calendar_view_mode"] = self.calendar_view_mode
        save_data()
        self.load_calendar()

    def calendar_keyboard_move(self, direction):
        if self.current_page != "Calendar" or NepaliDate is None:
            return
        if self.calendar_view_mode == "month":
            self.change_calendar_month(direction)
            return
        anchor = self.selected_calendar_ad or date.today().isoformat()
        try:
            target = date.fromisoformat(anchor) + timedelta(days=direction * (7 if self.calendar_view_mode == "week" else 1))
            bs_day = NepaliDate.from_date(target)
        except (ValueError, OverflowError):
            return
        self.selected_calendar_ad = target.isoformat()
        self.calendar_bs_year, self.calendar_bs_month = bs_day.year, bs_day.month
        self.load_calendar()

    def goto_bs_month(self):
        if NepaliDate is None:
            return
        year = simpledialog.askinteger("Go to BS month", "Bikram Sambat year:", initialvalue=self.calendar_bs_year or 2083, parent=self)
        if year is None:
            return
        month = simpledialog.askinteger("Go to BS month", "Month number (1–12):", initialvalue=self.calendar_bs_month or 1, minvalue=1, maxvalue=12, parent=self)
        if month is None:
            return
        try:
            NepaliDate(year, month, 1)
        except Exception:
            messagebox.showerror("Unsupported date", "That BS month is outside the supported calendar range.", parent=self)
            return
        self.calendar_bs_year, self.calendar_bs_month = year, month
        self.selected_calendar_ad = None
        self.load_calendar()

    def search_calendar_events(self):
        query = simpledialog.askstring("Find calendar event", "Search event or festival name:", parent=self)
        if not query or not query.strip():
            return
        query = query.strip().casefold()
        results = []
        for event in DATA.get("calendar_events", []):
            if query in " ".join(str(event.get(k, "")) for k in ("title", "description", "date")).casefold():
                results.append(f"{event.get('date','')} — {event.get('title','Event')}")
        for item in self.calendar_days_by_ad.values():
            for event in item.get("events", []):
                name = self.event_name(event, DATA.get("calendar_language", "ne"))
                if query in name.casefold():
                    results.append(f"{item.get('ad','')} — {name}")
        summary = "\n".join(results[:20]) if results else "No matching events found in the loaded month or your saved events."
        messagebox.showinfo("Calendar search", summary, parent=self)

    def manage_calendar_event(self):
        selected = self.selected_calendar_ad
        events = [event for event in DATA.get("calendar_events", [])
                  if not selected or any(item.get("id") == event.get("id") for item in self.events_for_date(selected))]
        if not events:
            messagebox.showinfo("No saved event", "Select a date with one of your saved events first.", parent=self)
            return
        labels = [f"{event.get('date','')} — {event.get('title','Event')}" for event in events]
        choice = simpledialog.askstring("Choose event", "Enter the number to edit or delete:\n" +
                                        "\n".join(f"{i+1}. {label}" for i, label in enumerate(labels)), parent=self)
        if choice is None:
            return
        try:
            event = events[int(choice)-1]
        except (ValueError, IndexError):
            messagebox.showerror("Event", "Enter one of the listed numbers.", parent=self)
            return
        action = messagebox.askyesnocancel("Manage event", "Yes: delete this event. No: edit its title and date. Cancel: keep it.", parent=self)
        if action is None:
            return
        if action:
            if messagebox.askyesno("Delete event", f"Delete '{event.get('title','Event')}'?", parent=self):
                DATA["calendar_events"].remove(event)
        else:
            title = simpledialog.askstring("Edit event", "Event name:", initialvalue=event.get("title", ""), parent=self)
            if not title or not title.strip():
                return
            event_date = simpledialog.askstring("Edit event", "Date (YYYY-MM-DD):", initialvalue=event.get("date", ""), parent=self)
            if event_date is None:
                return
            try:
                date.fromisoformat(event_date.strip())
            except ValueError:
                messagebox.showerror("Date format", "Enter a date as YYYY-MM-DD.", parent=self)
                return
            event.update({"title": title.strip()[:100], "date": event_date.strip()})
        save_data()
        self.load_calendar()

    def events_for_date(self, date_text):
        try:
            target = date.fromisoformat(date_text)
        except ValueError:
            return []
        found = []
        category_var = getattr(self, "calendar_category_var", None)
        selected_category = category_var.get() if category_var is not None else "All"
        for event in DATA.get("calendar_events", []):
            try:
                start = date.fromisoformat(event.get("date", ""))
            except ValueError:
                continue
            repeat = event.get("repeat", "Never")
            matches = target == start
            if repeat == "Daily":
                matches = target >= start
            elif repeat == "Weekly":
                matches = target >= start and target.weekday() == start.weekday()
            elif repeat == "Monthly":
                matches = target >= start and target.day == start.day
            elif repeat == "Yearly":
                matches = target >= start and (target.month, target.day) == (start.month, start.day)
            if matches:
                exceptions = event.get("exceptions", [])
                if isinstance(exceptions, list) and target.isoformat() in exceptions:
                    continue
                if selected_category != "All" and str(event.get("category", "Other")) != selected_category:
                    continue
                found.append({**event, "title": event.get("title", "Event")})
        if selected_category in {"All", "Exam"}:
            for task in DATA.get("tasks", []):
                if (isinstance(task, dict) and not task.get("archived") and task.get("status") != "Done"
                        and str(task.get("subject", "")).casefold() in {"exam", "test"}
                        and task.get("due") == date_text):
                    found.append({"id": f"exam-task-{task.get('id', '')}", "title": task.get("title", "Exam"),
                                  "date": date_text, "time": task.get("exam_time", ""),
                                  "category": "Exam", "color": self.theme["accent"], "exam": True})
        return found

    def add_calendar_event(self):
        selected = self.selected_calendar_ad or date.today().isoformat()
        title = simpledialog.askstring("New event", "Event name:", parent=self)
        if not title or not title.strip():
            return
        date_text = simpledialog.askstring("Event date", "Date (YYYY-MM-DD):", initialvalue=selected, parent=self)
        if date_text is None:
            return
        try:
            date.fromisoformat(date_text.strip())
        except ValueError:
            messagebox.showerror("Date format", "Enter a date as YYYY-MM-DD.", parent=self)
            return
        description = simpledialog.askstring("Event details", "Short note (optional):", parent=self) or ""
        all_day = messagebox.askyesno("All-day event", "Is this an all-day event?", parent=self)
        event_time = ""
        if not all_day:
            event_time = simpledialog.askstring("Event time", "Start time (HH:MM):", initialvalue="09:00", parent=self)
            if event_time is None:
                return
            try:
                event_time = datetime.strptime(event_time.strip(), "%H:%M").strftime("%H:%M")
            except ValueError:
                messagebox.showerror("Time format", "Use HH:MM, such as 09:30.", parent=self)
                return
        repeat = simpledialog.askstring("Repeat event", "Repeat: Never, Daily, Weekly, Monthly, or Yearly", initialvalue="Never", parent=self)
        if repeat is None:
            return
        repeat = repeat.strip().title()
        if repeat not in {"Never", "Daily", "Weekly", "Monthly", "Yearly"}:
            messagebox.showerror("Repeat option", "Choose Never, Daily, Weekly, Monthly, or Yearly.", parent=self)
            return
        categories = DATA.setdefault("calendar_categories", ["School", "Personal", "Other"])
        category = simpledialog.askstring("Event category", "Category (for example School, Exam, or Personal):",
                                          initialvalue="School", parent=self)
        if category is None:
            return
        category = category.strip()[:80] or "Other"
        if category.casefold() not in {str(item).casefold() for item in categories}:
            categories.append(category)
        event_color = colorchooser.askcolor(color=self.theme["accent"], title="Choose event color", parent=self)[1]
        if event_color is None:
            event_color = self.theme["accent"]
        reminder = simpledialog.askstring("Event reminder", "Reminder minutes before (0 for none):", initialvalue="0", parent=self)
        if reminder is None:
            return
        try:
            reminder = max(0, min(10080, int(reminder)))
        except ValueError:
            messagebox.showerror("Reminder", "Enter a number of minutes from 0 to 10080.", parent=self)
            return
        DATA.setdefault("calendar_events", []).append({
            "id": str(int(time.time() * 1000)), "title": title.strip()[:100],
            "date": date_text.strip(), "description": description.strip()[:500],
            "all_day": all_day, "time": event_time, "repeat": repeat, "reminder_minutes": reminder,
            "color": event_color, "category": category, "exceptions": [],
        })
        save_data()
        self.load_calendar()

    def duplicate_calendar_event(self):
        selected = self.selected_calendar_ad
        events = [event for event in DATA.get("calendar_events", [])
                  if isinstance(event, dict) and (not selected or any(item.get("id") == event.get("id")
                                                                        for item in self.events_for_date(selected)))]
        if not events:
            messagebox.showinfo("Duplicate event", "Select a date with one of your saved events first.", parent=self)
            return
        options = [f"{event.get('date', '')} — {event.get('title', 'Event')}" for event in events]
        choice = simpledialog.askstring("Duplicate event", "Choose an event by number:\n" +
            "\n".join(f"{i+1}. {label}" for i, label in enumerate(options)), parent=self)
        if choice is None:
            return
        try:
            source = events[int(choice) - 1]
        except (ValueError, IndexError):
            messagebox.showerror("Duplicate event", "Enter one of the listed numbers.", parent=self)
            return
        suggested = date.today().isoformat()
        try:
            suggested = (date.fromisoformat(source.get("date", suggested)) + timedelta(days=1)).isoformat()
        except (TypeError, ValueError, OverflowError):
            pass
        target = simpledialog.askstring("Duplicate event", "New date (YYYY-MM-DD):", initialvalue=suggested, parent=self)
        if target is None:
            return
        try:
            date.fromisoformat(target.strip())
        except ValueError:
            messagebox.showerror("Date format", "Enter a date as YYYY-MM-DD.", parent=self)
            return
        duplicate = copy.deepcopy(source)
        duplicate["id"] = str(time.time_ns())
        duplicate["date"] = target.strip()
        duplicate["repeat"] = "Never"
        DATA.setdefault("calendar_events", []).append(duplicate)
        save_data()
        self.load_calendar()

    def export_calendar_events(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export calendar events",
            defaultextension=".csv", filetypes=[("CSV files", "*.csv")],
            initialfile=f"DailyFit-calendar-{date.today().isoformat()}.csv")
        if not path:
            return
        columns = ("date", "time", "title", "description", "all_day", "repeat", "reminder_minutes", "color", "category", "exceptions")
        try:
            with Path(path).open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
                writer.writeheader()
                for event in DATA.get("calendar_events", []):
                    if isinstance(event, dict):
                        writer.writerow(event)
            messagebox.showinfo("Calendar exported", "Your saved events were exported as CSV.", parent=self)
        except (OSError, csv.Error) as exc:
            messagebox.showerror("Calendar export failed", str(exc), parent=self)

    def calendar_ics_menu(self):
        choice = messagebox.askyesnocancel("Calendar file", "Yes: import an ICS calendar file.\nNo: export your saved events to ICS.", parent=self)
        if choice is True:
            self.import_calendar_ics()
        elif choice is False:
            self.export_calendar_ics()

    def import_calendar_ics(self):
        path = filedialog.askopenfilename(parent=self, title="Import calendar events",
                                          filetypes=[("iCalendar files", "*.ics"), ("All files", "*.*")])
        if not path:
            return
        try:
            incoming = import_ics(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Calendar import failed", str(exc), parent=self)
            return
        if not incoming:
            messagebox.showinfo("Calendar import", "No supported calendar events were found in that file.", parent=self)
            return
        existing = {(str(event.get("date")), str(event.get("time")), str(event.get("title", "")).casefold())
                    for event in DATA.get("calendar_events", []) if isinstance(event, dict)}
        new_events = [event for event in incoming if (event["date"], event["time"], event["title"].casefold()) not in existing]
        preview = f"Found {len(incoming)} events; {len(new_events)} appear new and {len(incoming)-len(new_events)} match saved date, time, and title. Import the new events?"
        if not messagebox.askyesno("Preview ICS import", preview, parent=self):
            return
        if new_events:
            try:
                self.preserve_before_bulk_edit()
            except OSError as exc:
                messagebox.showerror("Calendar not imported", f"DailyFit could not create the safety copy: {exc}", parent=self)
                return
        for event in new_events:
            event["id"] = str(time.time_ns()) + f"-{len(DATA.get('calendar_events', []))}"
            event["reminder_minutes"] = 0
            event.setdefault("category", "Other")
            event.setdefault("exceptions", [])
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(event.get("color", ""))):
                event["color"] = self.theme["accent"]
        DATA.setdefault("calendar_events", []).extend(new_events)
        save_data()
        self.load_calendar()

    def export_calendar_ics(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export calendar events", defaultextension=".ics",
                                            filetypes=[("iCalendar files", "*.ics")], initialfile="DailyFit-calendar.ics")
        if not path:
            return
        try:
            Path(path).write_text(export_ics(DATA.get("calendar_events", [])), encoding="utf-8", newline="")
            messagebox.showinfo("Calendar exported", "Saved events were exported to an offline ICS file.", parent=self)
        except OSError as exc:
            messagebox.showerror("Calendar export failed", str(exc), parent=self)

    def import_school_closures(self):
        path = filedialog.askopenfilename(parent=self, title="Import school-closure dates",
                                          filetypes=[("CSV files", "*.csv"), ("Text files", "*.txt")])
        if not path:
            return
        try:
            days = parse_closure_csv(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Closure import failed", str(exc), parent=self)
            return
        if not days:
            messagebox.showinfo("Closure import", "No closure dates were found.", parent=self)
            return
        existing = DATA.setdefault("school_closures", [])
        fresh = [item for item in days if item not in existing]
        preview = f"Import {len(fresh)} new closure dates from {len(days)} valid dates?\n\n" + "\n".join(days[:8])
        if not messagebox.askyesno("Preview school closures", preview, parent=self):
            return
        if fresh:
            try:
                self.preserve_before_bulk_edit()
            except OSError as exc:
                messagebox.showerror("Closures not imported", f"DailyFit could not create the safety copy: {exc}", parent=self)
                return
        existing.extend(fresh)
        save_data()
        self.load_calendar()

    def skip_calendar_occurrence(self):
        selected = self.selected_calendar_ad
        if not selected:
            messagebox.showinfo("Skip occurrence", "Select a calendar date first.", parent=self)
            return
        events = [event for event in self.events_for_date(selected) if event.get("repeat") not in {None, "", "Never"}]
        if not events:
            messagebox.showinfo("Skip occurrence", "Select a date containing a repeated saved event.", parent=self)
            return
        labels = [f"{event.get('title', 'Event')} · {event.get('date', '')}" for event in events]
        choice = simpledialog.askstring("Skip one occurrence", "Enter the repeated event number to skip on this date:\n" +
                                        "\n".join(f"{index+1}. {label}" for index, label in enumerate(labels)), parent=self)
        if choice is None:
            return
        try:
            event = events[int(choice)-1]
        except (ValueError, IndexError):
            messagebox.showerror("Skip occurrence", "Choose one of the listed event numbers.", parent=self)
            return
        source = next((item for item in DATA.get("calendar_events", []) if item.get("id") == event.get("id")), None)
        if not source:
            return
        source.setdefault("exceptions", [])
        if selected not in source["exceptions"]:
            source["exceptions"].append(selected)
        save_data()
        self.load_calendar()

    def show_calendar_agenda(self):
        window = tk.Toplevel(self)
        window.title("DailyFit upcoming agenda")
        window.transient(self)
        window.geometry("680x520")
        window.configure(bg=self.theme["bg"])
        self.label(window, "UPCOMING AGENDA · NEXT 90 DAYS", 13, self.theme["accent"], True).pack(anchor="w", padx=16, pady=(14, 8))
        tree = ttk.Treeview(window, columns=("date", "time", "title", "category"), show="headings", height=18)
        for column, title, width in (("date", "Date", 110), ("time", "Time", 80), ("title", "Event", 300), ("category", "Category", 120)):
            tree.heading(column, text=title)
            tree.column(column, width=width, anchor="w")
        tree.pack(fill="both", expand=True, padx=16, pady=6)
        for offset in range(90):
            day = date.today() + timedelta(days=offset)
            for event in self.events_for_date(day.isoformat()):
                tree.insert("", "end", values=(day.isoformat(), self.display_event_time(event),
                                                  event.get("title", "Event"), event.get("category", "Other")))
        self.button(window, "Save print view…", self.export_calendar_print_view).pack(anchor="e", padx=16, pady=(2, 12))

    def export_calendar_print_view(self):
        rows = []
        for offset in range(90):
            day = date.today() + timedelta(days=offset)
            for event in self.events_for_date(day.isoformat()):
                rows.append((f"{day.isoformat()} · {self.display_event_time(event)}",
                             f"{event.get('title', 'Event')} · {event.get('category', 'Other')}"))
        path = filedialog.asksaveasfilename(parent=self, title="Save print-friendly agenda", defaultextension=".html",
                                            filetypes=[("HTML file", "*.html")], initialfile="DailyFit-agenda.html")
        if not path:
            return
        try:
            Path(path).write_text(printable_html("DailyFit · Upcoming 90-day agenda", rows), encoding="utf-8")
            messagebox.showinfo("Agenda saved", "The print-friendly HTML file was saved. Open it in a browser and choose Print.", parent=self)
        except OSError as exc:
            messagebox.showerror("Agenda export failed", str(exc), parent=self)

    def load_calendar(self, force=False):
        if self.calendar_loading:
            return
        if NepaliDate is None or patro_info is None:
            self.calendar_status.config(text="Nepali calendar package missing. Install the free requirements.txt packages.")
            return
        self.calendar_loading = True
        self.calendar_status.config(text="Loading offline calendar data…")
        try:
            if self.calendar_bs_year is None or self.calendar_bs_month is None:
                saved = DATA.get("calendar_view_bs", {})
                self.calendar_bs_year = saved.get("year")
                self.calendar_bs_month = saved.get("month")
            if self.calendar_bs_year is None or self.calendar_bs_month is None:
                today_bs = NepaliDate.from_date(date.today())
                self.calendar_bs_year, self.calendar_bs_month = today_bs.year, today_bs.month
            month_data = local_calendar_month(self.calendar_bs_year, self.calendar_bs_month)
            if month_data is None:
                raise RuntimeError("Calendar data is unavailable.")
            today_bs = NepaliDate.from_date(date.today())
            today_info = patro_info(today_bs)
            today_data = {
                "text": {"bs": {
                    "ne": f"{self.nepali_digits(today_bs.year)} {NEPALI_MONTHS_NE[today_bs.month]} {self.nepali_digits(today_bs.day)}",
                    "en": f"{today_bs.year} {NEPALI_MONTHS_EN[today_bs.month]} {today_bs.day}",
                }},
                "tithi": today_info.tithi.np if today_info.tithi else "",
            }
            DATA["calendar_view_bs"] = {"year": self.calendar_bs_year, "month": self.calendar_bs_month}
            save_data()
            self.calendar_loaded(month_data, today_data, self.calendar_bs_year, self.calendar_bs_month)
        except (ValueError, RuntimeError, OSError, AttributeError) as exc:
            self.calendar_loading = False
            self.calendar_status.config(text=f"Calendar data unavailable: {exc}")

    def calendar_set_initial_month(self, year, month, today_data, force=False):
        self.calendar_loading = False
        self.calendar_bs_year = year
        self.calendar_bs_month = month
        DATA["calendar_view_bs"] = {"year": year, "month": month}
        save_data()
        self.month_title.config(text=f"{NEPALI_MONTHS.get(month, 'BS')} {self.nepali_digits(year)}")
        self.load_calendar(force=force)

    def calendar_load_failed(self, today_data):
        self.calendar_loading = False
        self.calendar_status.config(text="Offline calendar data could not be loaded.")

    def calendar_loaded(self, month_data, today_data, year, month):
        self.calendar_loading = False
        for widget in self.calendar_cells.winfo_children():
            widget.destroy()
        self.calendar_cell_frames = {}
        self.calendar_days_by_ad = {}
        days = (month_data or {}).get("days", [])
        self.month_days = []
        if self.selected_calendar_ad not in {item.get("ad") for item in days}:
            self.selected_calendar_ad = None
        english = DATA.get("calendar_language") == "en"
        language = "en" if english else "ne"
        months = NEPALI_MONTHS_EN if english else NEPALI_MONTHS_NE
        self.calendar_weekdays = WEEKDAYS_EN if english else WEEKDAYS_NE
        month_name = months.get(month, f"BS {month}")
        year_text = str(year) if english else self.nepali_digits(year)
        self.month_title.config(text=f"{month_name} {year_text}")
        if today_data:
            today_text = today_data.get("text", {}).get("bs", {}).get(language, "")
            self.calendar_status.config(text=f"Today: {today_text}" if english else (f"आज: {today_text}" if today_text else "नेपाली पात्रो"))
        else:
            self.calendar_status.config(text="क्यास गरिएको पात्रो देखाइँदैछ।")

        monday_start = bool(DATA.get("week_starts_monday"))
        week_offset = 1 if monday_start else 0
        weekdays = self.calendar_weekdays[1:] + self.calendar_weekdays[:1] if monday_start else self.calendar_weekdays
        for column, weekday in enumerate(weekdays):
            label = tk.Label(
                self.calendar_cells, text=weekday, bg=self.theme["panel"],
                fg=self.theme["accent"], font=("Nirmala UI", 9, "bold"), pady=4
            )
            label.grid(row=0, column=column, sticky="nsew", padx=1, pady=1)
            self.calendar_cells.grid_columnconfigure(column, weight=1, uniform="calendar")

        if not days:
            tk.Label(
                self.calendar_cells, text="यो महिनाको डेटा भेटिएन। Refresh गर्नुहोस्।",
                bg=self.theme["bg"], fg=self.theme["muted"], font=("Nirmala UI", 10)
            ).grid(row=1, column=0, columnspan=7, sticky="w", padx=8, pady=12)
            return

        visible_days = list(days)
        if self.calendar_view_mode in {"week", "day"} and days:
            target_ad = self.selected_calendar_ad or date.today().isoformat()
            target_index = next((i for i, row_item in enumerate(days) if row_item.get("ad") == target_ad), 0)
            first_col = (days[0].get("weekday", 0) - week_offset) % 7
            target_week = (first_col + target_index) // 7
            if self.calendar_view_mode == "week":
                visible_days = [row_item for i, row_item in enumerate(days)
                                if (first_col + i) // 7 == target_week]
            else:
                visible_days = [days[target_index]]
        first_weekday = days[0].get("weekday", 0) if days else 0
        for index, item in enumerate(visible_days):
            bs = item.get("bs", {}) or {}
            bs_day = bs.get("day", index + 1)
            ad = item.get("ad", "")
            weekday_index = item.get("weekday", 0)
            col = (weekday_index - week_offset) % 7 if 0 <= weekday_index <= 6 else index % 7
            if self.calendar_view_mode == "day":
                row = 1
            elif self.calendar_view_mode == "week":
                visible_first = visible_days[0].get("weekday", 0)
                row = 1
            else:
                row = ((first_weekday - week_offset) % 7 + (bs_day - 1)) // 7 + 1
            personal_events = self.events_for_date(ad)
            patro_events = list(item.get("events", []) or [])
            events = patro_events + personal_events
            names = [self.event_name(event, language) for event in events]
            tithi = (item.get("text", {}).get("tithi", {}) or {}).get(language, "")
            is_holiday = bool(item.get("holiday")) or any(
                isinstance(event, dict)
                and event.get("holiday") == "national"
                and event.get("verified")
                for event in events
            )
            is_today = ad == date.today().isoformat()
            bg = self.theme["panel2"] if is_today else self.theme["panel"]
            fg = "#ff8d8d" if is_holiday or weekday_index == 6 else self.theme["fg"]
            frame = tk.Frame(
                self.calendar_cells, bg=bg, height=70,
                highlightbackground=self.theme["accent"] if is_today else self.theme["border"],
                highlightthickness=2 if is_today else 1
            )
            frame.grid(row=row, column=col, sticky="nsew", padx=1, pady=1)
            frame.grid_propagate(False)
            bs_label = str(bs_day) if english else self.nepali_digits(bs_day)
            ad_label = ""
            try:
                ad_label = date.fromisoformat(ad).strftime("%d %b")
            except ValueError:
                pass
            title = tk.Label(
                frame, text=f"{bs_label}   {ad_label}", bg=bg, fg=fg,
                font=("Segoe UI" if english else "Nirmala UI", 10, "bold"), anchor="w"
            )
            title.pack(fill="x", padx=4, pady=(2, 0))
            detail_parts = [part for part in [tithi, ", ".join(
                [self.event_name(event, language) for event in patro_events[:2]]) if patro_events else ""] if part]
            if is_holiday and not patro_events:
                detail_parts.append("बिदा")
            detail = "\n".join(detail_parts)
            sub = tk.Label(
                frame, text=detail, bg=bg, fg=self.theme["muted"],
                font=("Segoe UI" if english else "Nirmala UI", 8), anchor="w", justify="left", wraplength=92
            )
            sub.pack(fill="x", padx=4)
            for saved_event in personal_events[:2]:
                event_color = saved_event.get("color", self.theme["accent"])
                if not isinstance(event_color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", event_color):
                    event_color = self.theme["accent"]
                marker = tk.Label(frame, text=f"● {saved_event.get('title', 'Event')}", bg=bg,
                                  fg=event_color, font=("Segoe UI", 8), anchor="w", wraplength=92)
                marker.pack(fill="x", padx=4)
                marker.bind("<Button-1>", lambda _e, selected=ad: self.select_calendar_date(selected))
            self.month_days.append(ad)
            self.calendar_days_by_ad[ad] = item
            self.calendar_cell_frames[ad] = frame
            for widget in (frame, title, sub):
                widget.bind("<Button-1>", lambda _e, selected=ad: self.select_calendar_date(selected))
            self.calendar_cells.grid_rowconfigure(row, weight=1, minsize=72)
        upcoming = []
        for item in days:
            ad = item.get("ad", "")
            if ad < date.today().isoformat():
                continue
            names = [self.event_name(event, language) for event in (item.get("events", []) or []) + self.events_for_date(ad)]
            if names:
                upcoming.append(f"{ad}: {', '.join(names[:2])}")
        self.calendar_upcoming_label.config(text="Upcoming this month: " + ("  •  ".join(upcoming[:6]) if upcoming else "no saved events remaining this month"))

    @staticmethod
    def nepali_digits(value):
        table = str.maketrans("0123456789", "०१२३४५६७८९")
        return str(value).translate(table)

    def select_calendar_date(self, ad):
        self.selected_calendar_ad = ad
        item = self.calendar_days_by_ad.get(ad, {})
        language = DATA.get("calendar_language", "ne")
        bs_text = item.get("text", {}).get("bs", {}).get(language, "")
        tithi = (item.get("text", {}).get("tithi", {}) or {}).get(language, "")
        events = [self.event_name(event, language) for event in item.get("events", []) or []]
        details = " • ".join(part for part in [bs_text, tithi, ", ".join(events)] if part)
        if not details:
            details = ad
        self.calendar_status.config(text=f"चयनित: {details}")
        for saved_ad, frame in self.calendar_cell_frames.items():
            frame.configure(
                highlightbackground=self.theme["accent"] if saved_ad == ad else self.theme["border"],
                highlightthickness=2 if saved_ad == ad else 1
            )

    @staticmethod
    def event_name(event, language="ne"):
        if isinstance(event, str):
            return event
        if isinstance(event, dict):
            text = event.get("text", {})
            if isinstance(text, dict):
                localized = text.get(language) or text.get("en")
            else:
                localized = None
            return (localized or event.get("name_np") or event.get("name_ne")
                    or event.get("name") or event.get("title")
                    or event.get("name_en") or "पर्व/कार्यक्रम")
        return "पर्व/कार्यक्रम"

    def selected_calendar_date(self):
        return self.selected_calendar_ad

    def add_calendar_closure(self):
        selected = self.selected_calendar_date()
        if not selected:
            messagebox.showinfo("Select a date", "Select a date from the calendar first.", parent=self)
            return
        if selected not in DATA.setdefault("school_closures", []):
            DATA["school_closures"].append(selected)
            save_data()
        messagebox.showinfo("Saved", f"{selected} marked as a school-closed day.", parent=self)
        self.show_page("Calendar")

    def set_one_time_plan(self):
        selected = self.selected_calendar_date()
        if not selected:
            messagebox.showinfo("Select a date", "Select a calendar date first.", parent=self)
            return
        choice = simpledialog.askstring("One-time timetable", "Plan for this date: School, Home, Weekend, or Holiday", parent=self)
        if choice is None:
            return
        key = {"school": "school", "home": "home", "weekend": "weekend", "holiday": "holiday"}.get(choice.strip().casefold())
        if not key:
            messagebox.showerror("Plan", "Choose School, Home, Weekend, or Holiday.", parent=self)
            return
        DATA.setdefault("day_modes", {})[selected] = key
        save_data()
        messagebox.showinfo("Saved", f"A one-time {key} plan is set for {selected}.", parent=self)

    def remove_calendar_closure(self):
        selected = self.selected_calendar_date()
        if not selected:
            return
        if selected in DATA.get("school_closures", []):
            DATA["school_closures"].remove(selected)
            save_data()
            self.show_page("Calendar")
        else:
            messagebox.showinfo("Not a manual closure", "This date is not in your manual closure list.",
                                parent=self)

    def page_settings(self):
        self.label(self.page_host, "Personal settings stay on this computer. Your logs, notes and timetable are never uploaded.",
                   10, self.theme["muted"]).pack(anchor="w", pady=(0, 10))
        settings_search = tk.Frame(self.page_host, bg=self.theme["bg"])
        settings_search.pack(fill="x", pady=(0, 8))
        self.settings_search_var = tk.StringVar()
        search_entry = tk.Entry(settings_search, textvariable=self.settings_search_var, width=38,
                                bg=self.theme["panel"], fg=self.theme["fg"],
                                insertbackground=self.theme["fg"], relief="flat")
        search_entry.pack(side="left", ipady=6)
        search_entry.bind("<Return>", lambda _event: self.search_settings_controls())
        self.add_tooltip(search_entry, "Type a setting label and press Enter to jump to it.")
        self.button(settings_search, "Find setting", self.search_settings_controls).pack(side="left", padx=5)
        _, inner = self.card(self.page_host)
        self.label(inner, "APPEARANCE", 9, self.theme["muted"], True).pack(anchor="w")
        for name in (*THEMES.keys(), "Auto"):
            self.button(inner, name, lambda t=name: self.set_theme(t),
                        primary=(DATA.get("theme") == name)).pack(side="left", padx=(0, 7), pady=8)
        appearance = tk.Frame(inner, bg=self.theme["panel"])
        appearance.pack(fill="x", pady=5)
        self.ui_language_var = tk.StringVar(value=DATA.get("app_language", "en"))
        self.date_mode_var = tk.StringVar(value=DATA.get("calendar_date_mode", "Both"))
        self.density_var = tk.StringVar(value=DATA.get("ui_density", "Comfortable"))
        scale_value = float(DATA.get("font_scale", 1.0) or 1.0)
        self.font_size_var = tk.StringVar(value="Large" if scale_value >= 1.12 else "Small" if scale_value <= .92 else "Normal")
        self.start_page_var = tk.StringVar(value=DATA.get("start_page", "Dashboard"))
        tk.Label(appearance, text="App language", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        ttk.Combobox(appearance, textvariable=self.ui_language_var, values=["en", "ne"], width=5,
                     state="readonly").pack(side="left", padx=4)
        tk.Label(appearance, text="Dates", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left", padx=(8, 0))
        ttk.Combobox(appearance, textvariable=self.date_mode_var, values=["AD", "BS", "Both"], width=7,
                     state="readonly").pack(side="left", padx=4)
        tk.Label(appearance, text="Layout", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left", padx=(8, 0))
        ttk.Combobox(appearance, textvariable=self.density_var,
                     values=["Compact", "Comfortable", "Spacious"], width=12, state="readonly").pack(side="left", padx=4)
        tk.Label(appearance, text="Text", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left", padx=(8, 0))
        ttk.Combobox(appearance, textvariable=self.font_size_var, values=["Small", "Normal", "Large"], width=8,
                     state="readonly").pack(side="left", padx=4)
        page_row = tk.Frame(inner, bg=self.theme["panel"])
        page_row.pack(fill="x", pady=4)
        tk.Label(page_row, text="Open this page at launch", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        ttk.Combobox(page_row, textvariable=self.start_page_var,
                     values=["Dashboard", "Timetable", "Tasks", "Study", "Habits", "History", "Trainer", "Calendar", "Notes"],
                     width=14, state="readonly").pack(side="left", padx=6)
        self.high_contrast_var = tk.BooleanVar(value=bool(DATA.get("high_contrast", False)))
        tk.Checkbutton(page_row, text="High contrast", variable=self.high_contrast_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(side="left", padx=8)
        self.button(page_row, "Choose accent color…", self.choose_accent_color).pack(side="left", padx=5)
        self.button(page_row, "Save appearance", self.save_appearance, primary=True).pack(side="left", padx=5)
        shortcuts_frame = tk.Frame(inner, bg=self.theme["panel"])
        shortcuts_frame.pack(fill="x", pady=(7, 2))
        self.label(shortcuts_frame, "Custom page shortcuts (Ctrl + number)", 9,
                   self.theme["muted"], bg=self.theme["panel"]).pack(anchor="w")
        shortcut_grid = tk.Frame(shortcuts_frame, bg=self.theme["panel"])
        shortcut_grid.pack(anchor="w", pady=3)
        page_values = ["None", "Dashboard", "Timetable", "Tasks", "Study", "Habits", "History", "Trainer", "Calendar", "Notes", "Settings"]
        saved_shortcuts = DATA.get("page_shortcuts", DEFAULTS["page_shortcuts"])
        self.page_shortcut_vars = {}
        for idx in range(1, 10):
            variable = tk.StringVar(value=saved_shortcuts.get(str(idx), "None"))
            self.page_shortcut_vars[str(idx)] = variable
            tk.Label(shortcut_grid, text=f"Ctrl+{idx}", bg=self.theme["panel"], fg=self.theme["fg"]).grid(row=(idx-1)//3, column=((idx-1)%3)*2, padx=(4, 2), pady=2, sticky="w")
            ttk.Combobox(shortcut_grid, textvariable=variable, values=page_values, width=12,
                         state="readonly").grid(row=(idx-1)//3, column=((idx-1)%3)*2+1, padx=(0, 8), pady=2)
        self.button(shortcuts_frame, "Save shortcuts", self.save_page_shortcuts).pack(anchor="w", pady=(2, 0))
        self.button(shortcuts_frame, "Open compact study widget…", self.open_compact_widget).pack(anchor="w", pady=(3, 0))
        widgets_frame = tk.Frame(inner, bg=self.theme["panel"])
        widgets_frame.pack(fill="x", pady=(8, 2))
        self.label(widgets_frame, "Dashboard cards (select, then move up/down)", 9,
                   self.theme["muted"], bg=self.theme["panel"]).pack(anchor="w")
        order = DATA.get("dashboard_order", list(DEFAULTS["dashboard_order"]))
        self.dashboard_order_list = tk.Listbox(widgets_frame, height=5, width=20, exportselection=False,
                                               bg=self.theme["panel2"], fg=self.theme["fg"], relief="flat")
        self.dashboard_order_list.pack(side="left", pady=4)
        self.dashboard_order_list.bind("<B1-Motion>", self.drag_dashboard_card)
        self.dashboard_widget_vars = {}
        for key, title in (("live_clock", "Live clock & exam timer"), ("counters", "Counters"), ("timetable", "Timetable"),
                           ("periods", "Current / next"), ("exams", "Upcoming exams"),
                           ("nepali", "Nepali Patro")):
            var = tk.BooleanVar(value=bool(DATA.get("dashboard_widgets", {}).get(key, True)))
            self.dashboard_widget_vars[key] = var
            tk.Checkbutton(widgets_frame, text=title, variable=var, bg=self.theme["panel"], fg=self.theme["fg"],
                           selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                           activeforeground=self.theme["fg"]).pack(side="left", padx=5)
        for key in order:
            if key in DEFAULTS["dashboard_widgets"]:
                self.dashboard_order_list.insert("end", key)
        order_actions = tk.Frame(widgets_frame, bg=self.theme["panel"])
        order_actions.pack(side="left", padx=6)
        self.button(order_actions, "Move up", lambda: self.move_dashboard_card(-1)).pack(fill="x", pady=2)
        self.button(order_actions, "Move down", lambda: self.move_dashboard_card(1)).pack(fill="x", pady=2)
        self.button(order_actions, "Save dashboard cards", self.save_dashboard_layout).pack(fill="x", pady=2)
        glass = tk.Frame(inner, bg=self.theme["panel"])
        glass.pack(fill="x", pady=(5, 0))
        tk.Label(glass, text="Water glass size (mL)", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        self.water_step_var = tk.StringVar(value=str(DATA.get("water_step", 300)))
        tk.Entry(glass, textvariable=self.water_step_var, width=7, relief="flat",
                 bg=self.theme["panel2"], fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=6, ipady=4)
        self.button(glass, "Save glass size", lambda: self.set_water_step(self.water_step_var.get())).pack(side="left")

        _, inner = self.card(self.page_host)
        self.label(inner, "CALENDAR AND CLOCK", 9, self.theme["muted"], True).pack(anchor="w")
        pref = tk.Frame(inner, bg=self.theme["panel"])
        pref.pack(fill="x", pady=6)
        self.time_format_var = tk.StringVar(value=DATA.get("time_format", "12h"))
        self.language_var = tk.StringVar(value=DATA.get("calendar_language", "ne"))
        self.week_start_var = tk.BooleanVar(value=bool(DATA.get("week_starts_monday", False)))
        self.wellness_var = tk.BooleanVar(value=bool(DATA.get("wellness_enabled", True)))
        tk.Label(pref, text="Time", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        ttk.Combobox(pref, textvariable=self.time_format_var, values=["12h", "24h"], state="readonly", width=7).pack(side="left", padx=5)
        tk.Label(pref, text="Calendar language", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left", padx=(10, 0))
        ttk.Combobox(pref, textvariable=self.language_var, values=["ne", "en"], state="readonly", width=7).pack(side="left", padx=5)
        tk.Checkbutton(inner, text="Start calendar weeks on Monday", variable=self.week_start_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(anchor="w")
        tk.Checkbutton(inner, text="Show optional wellness prompts", variable=self.wellness_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(anchor="w")
        self.statistics_enabled_var = tk.BooleanVar(value=bool(DATA.get("statistics_enabled", True)))
        tk.Checkbutton(inner, text="Show task and study progress summaries",
                       variable=self.statistics_enabled_var, bg=self.theme["panel"], fg=self.theme["fg"],
                       selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                       activeforeground=self.theme["fg"]).pack(anchor="w", pady=(4, 0))
        self.label(inner, "This only hides task and study summaries; it keeps your saved records, reminders, and live exam timer.",
                   9, self.theme["muted"]).pack(anchor="w", pady=(0, 4))
        study_target = tk.Frame(inner, bg=self.theme["panel"])
        study_target.pack(anchor="w", pady=2)
        self.label(study_target, "Optional daily study target (minutes; 0 turns it off)", 9,
                   self.theme["fg"], bg=self.theme["panel"]).pack(side="left")
        self.daily_study_target_var = tk.StringVar(value=str(DATA.get("daily_study_limit_minutes", 0)))
        tk.Entry(study_target, textvariable=self.daily_study_target_var, width=7, relief="flat",
                 bg=self.theme["panel2"], fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=6, ipady=4)
        self.label(inner, "The target is a guide. It never stops a timer or locks a feature.",
                   9, self.theme["muted"]).pack(anchor="w")
        self.button(inner, "Save preferences", self.save_preferences, primary=True).pack(anchor="w", pady=5)

        _, inner = self.card(self.page_host)
        self.label(inner, "QUIET HOURS", 9, self.theme["muted"], True).pack(anchor="w")
        quiet = DATA.get("quiet_hours", DEFAULTS["quiet_hours"])
        self.quiet_enabled_var = tk.BooleanVar(value=bool(quiet.get("enabled", False)))
        self.quiet_start_var = tk.StringVar(value=quiet.get("start", "21:00"))
        self.quiet_end_var = tk.StringVar(value=quiet.get("end", "07:00"))
        tk.Checkbutton(inner, text="Mute reminders during quiet hours", variable=self.quiet_enabled_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(anchor="w")
        self.water_reminder_var = tk.BooleanVar(value=bool(DATA.get("water_reminders_enabled", False)))
        self.break_reminder_var = tk.BooleanVar(value=bool(DATA.get("break_reminders_enabled", False)))
        tk.Checkbutton(inner, text="Optional water reminder (at most every 90 minutes)", variable=self.water_reminder_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(anchor="w")
        tk.Checkbutton(inner, text="Optional screen-break reminder (at most every 90 minutes)", variable=self.break_reminder_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(anchor="w")
        quiet_row = tk.Frame(inner, bg=self.theme["panel"])
        quiet_row.pack(anchor="w", pady=5)
        self.label(quiet_row, "From", 9, self.theme["muted"], bg=self.theme["panel"]).pack(side="left")
        tk.Entry(quiet_row, textvariable=self.quiet_start_var, width=7).pack(side="left", padx=4)
        self.label(quiet_row, "until", 9, self.theme["muted"], bg=self.theme["panel"]).pack(side="left")
        tk.Entry(quiet_row, textvariable=self.quiet_end_var, width=7).pack(side="left", padx=4)
        self.button(inner, "Save quiet hours", self.save_quiet_hours).pack(anchor="w")

        _, inner = self.card(self.page_host)
        self.label(inner, "TIMETABLE REMINDERS", 9, self.theme["muted"], True).pack(anchor="w")
        self.reminder_var = tk.BooleanVar(value=DATA.get("reminders_enabled", True))
        tk.Checkbutton(inner, text="Notify me when a scheduled session starts",
                       variable=self.reminder_var, command=self.save_reminder_setting,
                       bg=self.theme["panel"], fg=self.theme["fg"],
                       selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                       activeforeground=self.theme["fg"]).pack(anchor="w", pady=6)
        self.label(inner, "DailyFit checks the timetable locally. It does not send your schedule anywhere.",
                   9, self.theme["muted"]).pack(anchor="w")
        alert_row = tk.Frame(inner, bg=self.theme["panel"])
        alert_row.pack(fill="x", pady=(8, 3))
        tk.Label(alert_row, text="Ready alert lead time (minutes)", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        self.period_lead_var = tk.StringVar(value=str(DATA.get("period_alert_minutes", 5)))
        tk.Entry(alert_row, textvariable=self.period_lead_var, width=5, relief="flat", bg=self.theme["panel2"],
                 fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=5, ipady=4)
        self.period_voice_var = tk.BooleanVar(value=bool(DATA.get("period_voice_enabled", True)))
        self.period_sound_var = tk.BooleanVar(value=bool(DATA.get("period_sound_enabled", True)))
        tk.Checkbutton(inner, text="Speak activity name and ‘be ready’ using built-in Windows voice",
                       variable=self.period_voice_var, bg=self.theme["panel"], fg=self.theme["fg"],
                       selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                       activeforeground=self.theme["fg"]).pack(anchor="w")
        tk.Checkbutton(inner, text="Play a sound with the ready alert", variable=self.period_sound_var,
                       bg=self.theme["panel"], fg=self.theme["fg"], selectcolor=self.theme["panel2"],
                       activebackground=self.theme["panel"], activeforeground=self.theme["fg"]).pack(anchor="w")
        voice_row = tk.Frame(inner, bg=self.theme["panel"])
        voice_row.pack(fill="x", pady=4)
        tk.Label(voice_row, text="Voice rate −10 to 10", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left")
        self.period_rate_var = tk.StringVar(value=str(DATA.get("period_voice_rate", 0)))
        tk.Entry(voice_row, textvariable=self.period_rate_var, width=4, relief="flat", bg=self.theme["panel2"],
                 fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=4, ipady=3)
        tk.Label(voice_row, text="Volume 0–100", bg=self.theme["panel"], fg=self.theme["fg"]).pack(side="left", padx=(10, 0))
        self.period_volume_var = tk.StringVar(value=str(DATA.get("period_voice_volume", 100)))
        tk.Entry(voice_row, textvariable=self.period_volume_var, width=5, relief="flat", bg=self.theme["panel2"],
                 fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=4, ipady=3)
        sound_row = tk.Frame(inner, bg=self.theme["panel"])
        sound_row.pack(fill="x", pady=4)
        self.period_sound_path_var = tk.StringVar(value=DATA.get("period_sound_path", ""))
        tk.Entry(sound_row, textvariable=self.period_sound_path_var, width=44, relief="flat", bg=self.theme["panel2"],
                 fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", ipady=4)
        self.button(sound_row, "Choose WAV…", self.choose_period_sound).pack(side="left", padx=5)
        self.button(sound_row, "Save alert settings", self.save_period_alert_settings, primary=True).pack(side="left")
        self.button(sound_row, "Preview", self.preview_period_alert).pack(side="left", padx=5)
        reminder_history_row = tk.Frame(inner, bg=self.theme["panel"])
        reminder_history_row.pack(anchor="w", pady=(6, 0))
        self.button(reminder_history_row, "View reminder history…", self.show_reminder_history).pack(side="left", padx=(0, 5))
        self.button(reminder_history_row, "Clear reminder history…", self.clear_reminder_history).pack(side="left", padx=5)

        _, inner = self.card(self.page_host)
        self.label(inner, "AUTOMATIC UPDATES", 9, self.theme["muted"], True).pack(anchor="w")
        self.label(inner, "GitHub repository (public), format: username/repository", 9,
                   self.theme["muted"]).pack(anchor="w", pady=(8, 2))
        self.repo_var = tk.StringVar(value=DATA.get("github_repo", ""))
        tk.Entry(inner, textvariable=self.repo_var, width=42, bg=self.theme["panel2"],
                 fg=self.theme["fg"], insertbackground=self.theme["fg"], relief="flat").pack(anchor="w", ipady=6)
        update_options = tk.Frame(inner, bg=self.theme["panel"])
        update_options.pack(anchor="w", pady=(5, 0))
        self.update_checks_var = tk.BooleanVar(value=bool(DATA.get("update_checks_enabled", True)))
        tk.Checkbutton(update_options, text="Check automatically (manual check stays available)",
                       variable=self.update_checks_var, bg=self.theme["panel"], fg=self.theme["fg"],
                       selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                       activeforeground=self.theme["fg"]).pack(side="left")
        self.update_channel_var = tk.StringVar(value=DATA.get("update_channel", "stable"))
        self.label(update_options, "Channel", 9, self.theme["muted"], bg=self.theme["panel"]).pack(side="left", padx=(12, 3))
        ttk.Combobox(update_options, textvariable=self.update_channel_var,
                     values=["stable", "preview"], state="readonly", width=9).pack(side="left")
        row = tk.Frame(inner, bg=self.theme["panel"])
        row.pack(anchor="w", pady=8)
        self.button(row, "Save repository", self.save_repo, primary=True).pack(side="left", padx=(0, 7))
        self.button(row, "Save update settings", self.save_update_preferences).pack(side="left", padx=(0, 7))
        self.button(row, "Check for updates now", lambda: self.check_for_updates(silent=False)).pack(side="left")
        self.label(inner, f"Installed version: {APP_VERSION}", 9, self.theme["muted"]).pack(anchor="w")
        self.label(inner, "Self-update activates after the project has a GitHub Release containing DailyFit.exe and DailyFit.exe.sha256.",
                   9, self.theme["muted"], wraplength=700).pack(anchor="w", pady=(4, 0))
        self.button(inner, "View installed update history", self.show_update_history).pack(anchor="w", pady=(4, 0))

        _, inner = self.card(self.page_host)
        self.label(inner, "WINDOWS STARTUP", 9, self.theme["muted"], True).pack(anchor="w")
        self.label(inner, "Start DailyFit after you sign in to Windows. Closing the window minimizes it; choose Exit in Settings to stop reminders.",
                   9, self.theme["muted"], wraplength=700).pack(anchor="w", pady=5)
        self.button(inner, "Enable Windows startup", self.enable_startup).pack(side="left", padx=(0, 7))
        self.button(inner, "Disable Windows startup", self.disable_startup).pack(side="left")

        _, inner = self.card(self.page_host)
        self.label(inner, "PRIVATE DATA BACKUP", 9, self.theme["muted"], True).pack(anchor="w")
        self.label(inner, "Backups stay on this PC unless you choose an export location. DailyFit never uploads your notes, tasks, or timetable.",
                   9, self.theme["muted"], wraplength=700).pack(anchor="w", pady=4)
        self.backup_status_label = self.label(inner, self.backup_status_text(), 9, self.theme["fg"], wraplength=700)
        self.backup_status_label.pack(anchor="w", pady=(2, 5))
        backup_row = tk.Frame(inner, bg=self.theme["panel"])
        backup_row.pack(anchor="w", pady=4)
        self.button(backup_row, "Export backup…", self.export_backup, primary=True).pack(side="left", padx=(0, 4))
        self.button(backup_row, "Restore backup…", self.import_backup).pack(side="left", padx=4)
        self.button(backup_row, "Choose auto-backup folder…", self.choose_backup_folder).pack(side="left", padx=4)
        retention = tk.Frame(inner, bg=self.theme["panel"])
        retention.pack(anchor="w", pady=(2, 5))
        self.label(retention, "Keep automatic daily backups", 9, self.theme["fg"], bg=self.theme["panel"]).pack(side="left")
        self.backup_retention_var = tk.StringVar(value=str(DATA.get("backup_retention_count", 30)))
        tk.Entry(retention, textvariable=self.backup_retention_var, width=5, relief="flat",
                 bg=self.theme["panel2"], fg=self.theme["fg"], insertbackground=self.theme["fg"]).pack(side="left", padx=5, ipady=4)
        self.label(retention, "files (0 disables cleanup; otherwise 1–365)", 9, self.theme["muted"], bg=self.theme["panel"]).pack(side="left")
        self.button(retention, "Save retention", self.save_backup_retention).pack(side="left", padx=6)
        sections_row = tk.Frame(inner, bg=self.theme["panel"])
        sections_row.pack(anchor="w", pady=(2, 4))
        self.button(sections_row, "Export chosen data sections…", self.export_selected_data).pack(side="left", padx=(0, 5))
        self.button(sections_row, "Restore chosen sections…", self.restore_selected_data).pack(side="left", padx=5)
        data_health = tk.Frame(inner, bg=self.theme["panel"])
        data_health.pack(anchor="w", pady=(2, 4))
        self.button(data_health, "Check data health", self.check_data_health).pack(side="left", padx=(0, 5))
        self.button(data_health, "Verify backup file…", self.verify_backup_file).pack(side="left", padx=5)
        self.button(data_health, "Export recovery values…", self.export_recovery_values).pack(side="left", padx=5)
        self.button(inner, "Clear all saved app data…", self.clear_all_data).pack(anchor="w", pady=4)
        self.button(inner, "Clear automatic backups…", self.clear_backups).pack(anchor="w", pady=4)
        self.button(inner, "About and open-source notices", self.show_open_source_notices).pack(anchor="w", pady=4)
        self.button(inner, "Help center and keyboard shortcuts", self.show_help_center).pack(anchor="w", pady=4)
        self.button(inner, "Export private diagnostic report…", self.export_diagnostic_report).pack(anchor="w", pady=4)
        self.button(self.page_host, "Exit DailyFit completely", self.exit_app).pack(anchor="e", pady=10)

    def show_help_center(self):
        window = tk.Toplevel(self)
        window.title("DailyFit help")
        window.transient(self)
        window.geometry("620x470")
        window.configure(bg=self.theme["bg"])
        self.label(window, "DAILYFIT HELP", 16, self.theme["accent"], True).pack(anchor="w", padx=20, pady=(18, 8))
        guide = tk.Text(window, wrap="word", height=16, bg=self.theme["panel"], fg=self.theme["fg"],
                        insertbackground=self.theme["fg"], relief="flat", padx=14, pady=12)
        guide.pack(fill="both", expand=True, padx=20, pady=5)
        guide.insert("1.0", (
            "Getting started\n"
            "• Dashboard shows today’s local timetable and counters. Use Timetable to edit a plan.\n"
            "• Tasks stores homework, due dates, priorities and exam countdowns. Study tracks subjects, chapters and marks.\n"
            "• Calendar stores your events; Notes stores private notes and reflections on this computer.\n"
            "• Settings lets you change the appearance, quiet hours, reminders and backups. Export a backup before moving to another PC.\n\n"
            "Keyboard shortcuts\n"
            "• Ctrl+K — open quick actions or search local records.\n"
            "• Ctrl+1…Ctrl+9 — open Dashboard, Timetable, Tasks, Study, Habits, History, Trainer, Calendar or Notes.\n"
            "• Scroll a page with the mouse wheel or a two-finger touchpad swipe. Page Up / Page Down moves one screen; Ctrl+Home / Ctrl+End jumps to the top or bottom.\n"
            "• In Calendar, Alt+Left / Alt+Right moves by the selected calendar view; Alt+Home returns to today.\n\n"
            "Privacy and recovery\n"
            "DailyFit does not upload your notes or planner data. The update checker contacts the public GitHub release page only when it checks for updates. Keep backup files private. If saved data needs repair, DailyFit keeps a safety copy and tells you where to find it."
        ))
        guide.configure(state="disabled")
        self.button(window, "Close", window.destroy).pack(anchor="e", padx=20, pady=(0, 14))

    def export_diagnostic_report(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export private diagnostic report",
            defaultextension=".txt", filetypes=[("Text files", "*.txt")],
            initialfile=f"DailyFit-diagnostics-{date.today().isoformat()}.txt")
        if not path:
            return
        try:
            backup_folder = Path(DATA.get("backup_dir") or BACKUP_DIR)
            backup_count = sum(1 for item in backup_folder.glob("DailyFit-*.json") if item.is_file()) if backup_folder.exists() else 0
            dependency_status = {}
            for name in ("winotify", "pystray", "PIL", "nepdate", "nepdate_patro"):
                try:
                    dependency_status[name] = "available" if importlib.util.find_spec(name) else "missing"
                except (ImportError, ValueError, ModuleNotFoundError):
                    dependency_status[name] = "missing"
            report = [
                f"DailyFit version: {APP_VERSION}",
                f"Python version: {sys.version.split()[0]}",
                f"Platform: {sys.platform}",
                f"Data schema: {DATA.get('data_schema_version', 0)}",
                f"Saved data file exists: {DATA_FILE.exists()}",
                f"Automatic backup files: {backup_count}",
                f"Saved record counts: tasks={len(DATA.get('tasks', []))}, notes={len(DATA.get('notes_entries', []))}, events={len(DATA.get('calendar_events', []))}, study chapters={len(DATA.get('study_chapters', []))}",
                "Optional dependency status: " + ", ".join(f"{name}={status}" for name, status in dependency_status.items()),
                "This report excludes note text, task titles, timetable entries, and personal log contents.",
            ]
            Path(path).write_text("\n".join(report) + "\n", encoding="utf-8")
            messagebox.showinfo("Diagnostic report", "The local-only diagnostic report was saved.", parent=self)
        except OSError as exc:
            messagebox.showerror("Diagnostic report failed", str(exc), parent=self)

    def search_settings_controls(self):
        query = self.settings_search_var.get().strip().casefold()
        if not query:
            return
        found = []
        def visit(widget):
            try:
                text = str(widget.cget("text"))
            except (tk.TclError, AttributeError):
                text = ""
            if query in text.casefold():
                found.append(widget)
            for child in widget.winfo_children():
                visit(child)
        visit(self.page_host)
        if not found:
            messagebox.showinfo("Settings search", "No setting label matched. Try a shorter word such as theme, date, reminder, backup, or update.", parent=self)
            return
        self.update_idletasks()
        canvas = self.page_scroll_canvas
        bounds = canvas.bbox("all")
        content_height = max(1, bounds[3] - bounds[1]) if bounds else 1
        viewport_offset = canvas.yview()[0] * content_height
        target_y = viewport_offset + found[0].winfo_rooty() - canvas.winfo_rooty()
        canvas.yview_moveto(max(0, min(1, target_y / content_height)))
        try:
            found[0].focus_set()
        except tk.TclError:
            pass

    def set_theme(self, name):
        DATA["theme"] = name
        save_data()
        self.rebuild_theme()

    def choose_accent_color(self):
        chosen = colorchooser.askcolor(color=DATA.get("accent_color") or self.theme["accent"],
                                       title="Choose DailyFit accent", parent=self)
        if chosen and chosen[1]:
            DATA["accent_color"] = chosen[1]
            save_data()
            self.rebuild_theme()

    def save_appearance(self):
        DATA["app_language"] = self.ui_language_var.get() if self.ui_language_var.get() in {"en", "ne"} else "en"
        DATA["calendar_date_mode"] = self.date_mode_var.get() if self.date_mode_var.get() in {"AD", "BS", "Both"} else "Both"
        DATA["ui_density"] = self.density_var.get() if self.density_var.get() in {"Compact", "Comfortable", "Spacious"} else "Comfortable"
        DATA["font_scale"] = {"Small": .9, "Normal": 1.0, "Large": 1.15}.get(self.font_size_var.get(), 1.0)
        DATA["start_page"] = self.start_page_var.get()
        DATA["high_contrast"] = bool(self.high_contrast_var.get())
        save_data()
        self.rebuild_theme()

    def save_page_shortcuts(self):
        allowed = {"Dashboard", "Timetable", "Tasks", "Study", "Habits", "History", "Trainer", "Calendar", "Notes", "Settings"}
        values = {}
        for key, variable in getattr(self, "page_shortcut_vars", {}).items():
            value = variable.get()
            values[key] = value if value in allowed else ""
        DATA["page_shortcuts"] = values
        save_data()
        messagebox.showinfo("Shortcuts saved", "Ctrl+1 through Ctrl+9 now open the pages you selected.", parent=self)

    def backup_status_text(self):
        folder = Path(DATA.get("backup_dir") or BACKUP_DIR)
        try:
            backups = sorted((path for path in folder.glob("DailyFit-*.json") if path.is_file()),
                             key=lambda path: path.stat().st_mtime, reverse=True)
        except OSError:
            backups = []
        if not backups:
            return f"Backup status: no local backup found yet. Backup folder: {folder}"
        latest = backups[0]
        try:
            stamp = datetime.fromtimestamp(latest.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            stamp = "time unavailable"
        return f"Backup status: {len(backups)} local backup file(s). Latest: {latest.name} ({stamp}). Folder: {folder}"

    def save_backup_retention(self):
        try:
            value = int(self.backup_retention_var.get().strip())
            if not 0 <= value <= 365:
                raise ValueError
        except (ValueError, TypeError):
            messagebox.showerror("Backup retention", "Enter 0 to disable cleanup, or choose 1 to 365 daily backup files.", parent=self)
            return
        folder = Path(DATA.get("backup_dir") or BACKUP_DIR)
        to_remove = prune_daily_backups(folder, value, dry_run=True) if value else 0
        if to_remove and not messagebox.askyesno("Remove older automatic backups?",
                f"Keeping {value} dated daily backups would remove {to_remove} older automatic backup file(s). Other named safety copies are kept. Continue?", parent=self):
            return
        DATA["backup_retention_count"] = value
        save_data()
        removed = prune_daily_backups(folder, value) if value else 0
        self.backup_status_label.config(text=self.backup_status_text())
        messagebox.showinfo("Backup retention saved", f"DailyFit will keep up to {value} dated automatic backups. {removed} older automatic backup(s) were removed. Migration, recovery, and other named backup files are kept.", parent=self)

    def check_data_health(self):
        findings = inspect_data_integrity(DATA)
        schema = DATA.get("data_schema_version", 0)
        messagebox.showinfo("Local data health", f"Saved data schema: {schema}\n\n" +
                            "\n".join(f"• {item}" for item in findings), parent=self)

    def verify_backup_file(self):
        path = filedialog.askopenfilename(parent=self, title="Verify a DailyFit backup",
            filetypes=[("JSON backup", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            incoming = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(incoming, dict) or not any(key in incoming for key in ("weekday_schedule", "tasks", "notes_entries")):
                raise ValueError("This file does not look like a DailyFit backup.")
            checked = validate_backup_data(incoming)
            counts = []
            for key, title in (("tasks", "tasks"), ("notes_entries", "notes"),
                               ("habits", "habits"), ("calendar_events", "calendar events"),
                               ("study_chapters", "study chapters"), ("flashcards", "flashcards")):
                value = checked.get(key, [])
                counts.append(f"{title}: {len(value) if isinstance(value, list) else 0}")
            findings = inspect_data_integrity(checked)
            quarantine = checked.get("recovery_quarantine", [])
            issue_count = len(quarantine) if isinstance(quarantine, list) else 0
            summary = ("Backup JSON is readable.\n" + "\n".join(counts) +
                       f"\n\nValues needing recovery review: {issue_count}\nData health:\n" +
                       "\n".join(f"• {item}" for item in findings) + "\n\nNo data was restored or changed.")
            messagebox.showinfo("Backup verified", summary, parent=self)
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Backup verification failed", str(exc), parent=self)

    def export_recovery_values(self):
        values = DATA.get("recovery_quarantine", [])
        if not isinstance(values, list) or not values:
            messagebox.showinfo("Recovery area", "There are no quarantined saved values to export.", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, title="Export recovered values for review",
            defaultextension=".json", filetypes=[("JSON file", "*.json")],
            initialfile=f"DailyFit-recovery-values-{date.today().isoformat()}.json")
        if not path:
            return
        try:
            atomic_save_json(Path(path), {"format": "DailyFit recovery values", "schema": SCHEMA_VERSION,
                                          "recovery_values": values})
            messagebox.showinfo("Recovery values exported", "A review copy was saved. DailyFit has kept the original values in its local recovery area and has not reloaded them into the app.", parent=self)
        except OSError as exc:
            messagebox.showerror("Recovery export failed", str(exc), parent=self)

    def move_dashboard_card(self, offset):
        selection = self.dashboard_order_list.curselection()
        if not selection:
            return
        old = selection[0]
        new = old + offset
        if not 0 <= new < self.dashboard_order_list.size():
            return
        value = self.dashboard_order_list.get(old)
        self.dashboard_order_list.delete(old)
        self.dashboard_order_list.insert(new, value)
        self.dashboard_order_list.selection_set(new)

    def drag_dashboard_card(self, event):
        current = self.dashboard_order_list.curselection()
        if not current:
            return
        target = self.dashboard_order_list.nearest(event.y)
        old = current[0]
        if target == old:
            return
        value = self.dashboard_order_list.get(old)
        self.dashboard_order_list.delete(old)
        self.dashboard_order_list.insert(target, value)
        self.dashboard_order_list.selection_clear(0, "end")
        self.dashboard_order_list.selection_set(target)

    def save_dashboard_layout(self):
        DATA["dashboard_widgets"] = {key: bool(var.get()) for key, var in self.dashboard_widget_vars.items()}
        DATA["dashboard_order"] = list(self.dashboard_order_list.get(0, "end"))
        save_data()
        self.show_page("Dashboard")

    def save_reminder_setting(self):
        DATA["reminders_enabled"] = bool(self.reminder_var.get())
        save_data()

    def save_period_alert_settings(self):
        try:
            lead = int(self.period_lead_var.get())
            rate = int(self.period_rate_var.get())
            volume = int(self.period_volume_var.get())
            if not 0 <= lead <= 60 or not -10 <= rate <= 10 or not 0 <= volume <= 100:
                raise ValueError
        except ValueError:
            messagebox.showerror("Check alert values", "Lead time: 0–60 minutes; voice rate: −10–10; volume: 0–100.", parent=self)
            return
        sound_path = self.period_sound_path_var.get().strip()
        if sound_path and not Path(sound_path).is_file():
            messagebox.showerror("Sound file", "Choose an existing WAV file, or clear the sound path to use the Windows sound.", parent=self)
            return
        DATA.update({
            "period_alert_minutes": lead,
            "period_voice_enabled": bool(self.period_voice_var.get()),
            "period_sound_enabled": bool(self.period_sound_var.get()),
            "period_voice_rate": rate,
            "period_voice_volume": volume,
            "period_sound_path": sound_path,
        })
        save_data()
        messagebox.showinfo("Saved", "Period reminder settings saved.", parent=self)

    def choose_period_sound(self):
        chosen = filedialog.askopenfilename(parent=self, title="Choose a reminder sound",
                                            filetypes=[("WAV sound", "*.wav")])
        if chosen:
            self.period_sound_path_var.set(chosen)

    def preview_period_alert(self):
        self.announce_period_soon("Sample period")

    def save_preferences(self):
        try:
            study_target = int(self.daily_study_target_var.get().strip())
            if not 0 <= study_target <= 1440:
                raise ValueError
        except (ValueError, TypeError):
            messagebox.showerror("Study target", "Enter 0 to turn the target off, or a number from 1 to 1440 minutes.", parent=self)
            return
        DATA["time_format"] = self.time_format_var.get() if self.time_format_var.get() in {"12h", "24h"} else "12h"
        DATA["calendar_language"] = self.language_var.get() if self.language_var.get() in {"en", "ne"} else "ne"
        DATA["week_starts_monday"] = bool(self.week_start_var.get())
        DATA["wellness_enabled"] = bool(self.wellness_var.get())
        DATA["statistics_enabled"] = bool(self.statistics_enabled_var.get())
        DATA["daily_study_limit_minutes"] = study_target
        save_data()
        self.show_page(self.current_page)

    def save_quiet_hours(self):
        start, end = self.quiet_start_var.get().strip(), self.quiet_end_var.get().strip()
        try:
            datetime.strptime(start, "%H:%M")
            datetime.strptime(end, "%H:%M")
        except ValueError:
            messagebox.showerror("Time format", "Enter quiet hours as HH:MM (24-hour time).", parent=self)
            return
        DATA["quiet_hours"] = {"enabled": bool(self.quiet_enabled_var.get()), "start": start, "end": end}
        DATA["water_reminders_enabled"] = bool(self.water_reminder_var.get())
        DATA["break_reminders_enabled"] = bool(self.break_reminder_var.get())
        save_data()
        messagebox.showinfo("Saved", "Quiet hours saved.", parent=self)

    def automatic_backup(self):
        today = date.today().isoformat()
        if self.last_backup_date != today:
            try:
                folder = Path(DATA.get("backup_dir") or BACKUP_DIR)
                folder.mkdir(parents=True, exist_ok=True)
                if DATA_FILE.exists():
                    target = folder / f"DailyFit-{today}.json"
                    if not target.exists():
                        atomic_copy_file(DATA_FILE, target)
                    retention_count = DATA.get("backup_retention_count", 0)
                    if isinstance(retention_count, int) and not isinstance(retention_count, bool) and 1 <= retention_count <= 365:
                        prune_daily_backups(folder, retention_count)
                self.last_backup_date = today
            except OSError:
                pass
        self.after(3600000, self.automatic_backup)

    def save_visible_editors(self):
        if self.current_page == "Notes" and self.notes_dirty:
            self.save_notes_silent()
        if self.current_page == "Timetable" and self.schedule_dirty:
            self.save_schedule()
            if self.schedule_dirty:
                return False
        return True

    def choose_data_sections(self, title, options, on_accept):
        window = tk.Toplevel(self)
        window.title(title)
        window.transient(self)
        window.geometry("520x500")
        window.configure(bg=self.theme["bg"])
        tk.Label(window, text="Choose the data sections to include. Each chosen section will be handled as a whole.",
                 bg=self.theme["bg"], fg=self.theme["muted"], wraplength=470, justify="left").pack(anchor="w", padx=16, pady=(14, 8))
        body = tk.Frame(window, bg=self.theme["panel"])
        body.pack(fill="both", expand=True, padx=16, pady=4)
        canvas = tk.Canvas(body, bg=self.theme["panel"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        checklist = tk.Frame(canvas, bg=self.theme["panel"])
        checklist.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=checklist, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        variables = {}
        for key, label in options:
            variable = tk.BooleanVar(value=False)
            variables[key] = variable
            tk.Checkbutton(checklist, text=label, variable=variable, bg=self.theme["panel"], fg=self.theme["fg"],
                           selectcolor=self.theme["panel2"], activebackground=self.theme["panel"],
                           activeforeground=self.theme["fg"], anchor="w").pack(fill="x", padx=8, pady=2)
        actions = tk.Frame(window, bg=self.theme["bg"])
        actions.pack(fill="x", padx=16, pady=(5, 14))
        self.button(actions, "Select all", lambda: [var.set(True) for var in variables.values()]).pack(side="left")
        self.button(actions, "Clear", lambda: [var.set(False) for var in variables.values()]).pack(side="left", padx=5)

        def accept():
            selected = [key for key, variable in variables.items() if variable.get()]
            if not selected:
                messagebox.showinfo("Choose data sections", "Select at least one data section.", parent=window)
                return
            window.destroy()
            on_accept(selected)

        self.button(actions, "Continue", accept, primary=True).pack(side="right")
        self.button(actions, "Cancel", window.destroy).pack(side="right", padx=5)

    def export_selected_data(self):
        if not self.save_visible_editors():
            return
        options = [(key, title) for key, title in DATA_SECTION_LABELS.items()
                   if key in DATA and isinstance(DATA.get(key), (list, dict))]

        def write_selected(keys):
            path = filedialog.asksaveasfilename(parent=self, title="Export selected DailyFit sections",
                defaultextension=".json", filetypes=[("JSON file", "*.json")],
                initialfile=f"DailyFit-selected-{date.today().isoformat()}.json")
            if not path:
                return
            payload = {"format": "DailyFit selected sections", "data_schema_version": SCHEMA_VERSION,
                       "sections": keys, "data": {key: DATA[key] for key in keys}}
            try:
                atomic_save_json(Path(path), payload)
                messagebox.showinfo("Selected data exported", f"Exported {len(keys)} selected sections. The file may contain private information; keep it somewhere safe.", parent=self)
            except OSError as exc:
                messagebox.showerror("Selected export failed", str(exc), parent=self)

        self.choose_data_sections("Export selected data", options, write_selected)

    def restore_selected_data(self):
        path = filedialog.askopenfilename(parent=self, title="Choose a DailyFit backup",
            filetypes=[("JSON backup", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("The selected file is not a DailyFit JSON backup.")
            source = raw.get("data") if raw.get("format") == "DailyFit selected sections" else raw
            if not isinstance(source, dict):
                raise ValueError("The backup's data section is invalid.")
            validated = validate_backup_data(source)
            options = [(key, DATA_SECTION_LABELS[key]) for key in DATA_SECTION_LABELS if key in source]
            if isinstance(source.get("notes"), str) and source.get("notes") and not source.get("notes_entries"):
                options.append(("notes_entries", DATA_SECTION_LABELS["notes_entries"]))
            if not options:
                raise ValueError("The backup does not contain supported data sections.")
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Backup not restored", str(exc), parent=self)
            return

        def apply_selected(keys):
            counts = []
            for key in keys:
                value = validated.get(key)
                count = len(value) if isinstance(value, (list, dict)) else 1
                counts.append(f"{DATA_SECTION_LABELS.get(key, key)}: {count}")
            preview = "These selected sections will replace their current sections:\n\n" + "\n".join(counts)
            quarantine = validated.get("recovery_quarantine", [])
            if isinstance(quarantine, list) and quarantine:
                preview += f"\n\n{len(quarantine)} invalid saved value(s) will be preserved in the recovery area for review."
            if not messagebox.askyesno("Preview selected restore", preview +
                    "\n\nDailyFit will make a safety copy first. Continue?", parent=self):
                return
            if not self.save_visible_editors():
                return
            try:
                save_data()
                self.write_backup_copy("before-selective-restore")
            except OSError as exc:
                messagebox.showerror("Backup not restored", f"DailyFit could not create the safety copy: {exc}", parent=self)
                return
            previous = {key: copy.deepcopy(DATA.get(key)) for key in keys}
            quarantine = validated.get("recovery_quarantine", [])
            if isinstance(quarantine, list) and quarantine:
                previous["recovery_quarantine"] = copy.deepcopy(DATA.get("recovery_quarantine", []))
            previous_schema = DATA.get("data_schema_version", SCHEMA_VERSION)
            try:
                for key in keys:
                    DATA[key] = copy.deepcopy(validated[key])
                if isinstance(quarantine, list) and quarantine:
                    existing_quarantine = DATA.get("recovery_quarantine", [])
                    if not isinstance(existing_quarantine, list):
                        existing_quarantine = []
                    DATA["recovery_quarantine"] = existing_quarantine + copy.deepcopy(quarantine)
                DATA["data_schema_version"] = SCHEMA_VERSION
                save_data()
            except OSError as exc:
                for key, value in previous.items():
                    DATA[key] = value
                DATA["data_schema_version"] = previous_schema
                messagebox.showerror("Backup not restored", f"DailyFit could not save the selected data. Your current records remain loaded.\n\n{exc}", parent=self)
                return
            issue_text = f" {len(quarantine)} questionable value(s) were kept for recovery review." if isinstance(quarantine, list) and quarantine else ""
            messagebox.showinfo("Selected data restored", f"Restored {len(keys)} selected section(s). Other sections were kept.{issue_text}", parent=self)
            self.show_page("Dashboard")

        self.choose_data_sections("Restore selected sections", options, apply_selected)

    def export_backup(self):
        path = filedialog.asksaveasfilename(parent=self, title="Export DailyFit backup",
                                            defaultextension=".json", filetypes=[("JSON backup", "*.json")],
                                            initialfile=f"DailyFit-{date.today().isoformat()}.json")
        if not path:
            return
        try:
            save_data()
            atomic_save_json(Path(path), DATA)
            messagebox.showinfo("Backup exported", "Your backup was saved. Keep this file private.", parent=self)
        except OSError as exc:
            messagebox.showerror("Backup failed", str(exc), parent=self)

    def choose_backup_folder(self):
        folder = filedialog.askdirectory(parent=self, title="Choose a private auto-backup folder")
        if folder:
            DATA["backup_dir"] = folder
            save_data()
            messagebox.showinfo("Saved", "Automatic backups will use that folder.", parent=self)

    def import_backup(self):
        path = filedialog.askopenfilename(parent=self, title="Restore DailyFit backup",
                                          filetypes=[("JSON backup", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            incoming = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(incoming, dict) or not any(key in incoming for key in ("weekday_schedule", "tasks", "notes_entries")):
                raise ValueError("This file does not look like a DailyFit backup.")
            restored = validate_backup_data(incoming)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Backup not restored", str(exc), parent=self)
            return
        preview = (
            f"Schedules: {sum(isinstance(incoming.get(key), list) for key in ('weekday_schedule', 'home_schedule', 'weekend_schedule', 'holiday_schedule'))} plans\n"
            f"Tasks: {len(incoming.get('tasks', [])) if isinstance(incoming.get('tasks'), list) else 0}\n"
            f"Habits: {len(incoming.get('habits', [])) if isinstance(incoming.get('habits'), list) else 0}\n"
            f"Notes: {len(incoming.get('notes_entries', [])) if isinstance(incoming.get('notes_entries'), list) else 0}\n"
            f"Calendar events: {len(incoming.get('calendar_events', [])) if isinstance(incoming.get('calendar_events'), list) else 0}\n"
            f"Counter days: {len(incoming.get('counts', {})) if isinstance(incoming.get('counts'), dict) else 0}"
        )
        if not messagebox.askyesno("Backup preview", preview + "\n\nRestore this saved data?", parent=self):
            return
        if not messagebox.askyesno("Restore backup", "This replaces the current app data. A safety backup will be created first. Continue?", parent=self):
            return
        try:
            self.write_backup_copy()
        except OSError as exc:
            messagebox.showerror("Backup not restored", f"DailyFit could not create the safety copy: {exc}", parent=self)
            return
        previous = copy.deepcopy(DATA)
        DATA.clear()
        DATA.update(restored)
        try:
            save_data()
        except OSError as exc:
            DATA.clear()
            DATA.update(previous)
            messagebox.showerror("Backup not restored", f"DailyFit could not save the restored data. Your current data remains loaded.\n\n{exc}", parent=self)
            return
        messagebox.showinfo("Backup restored", "Saved app data was restored.", parent=self)
        self.show_page("Dashboard")

    def write_backup_copy(self, label="before-restore"):
        if not DATA_FILE.exists():
            return
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        if label not in {"before-restore", "before-bulk-edit", "before-selective-restore"}:
            label = "before-restore"
        target = BACKUP_DIR / f"DailyFit-{label}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
        atomic_copy_file(DATA_FILE, target)

    def preserve_before_bulk_edit(self):
        save_data()
        self.write_backup_copy("before-bulk-edit")

    def clear_all_data(self):
        if not messagebox.askyesno("Clear saved data", "This permanently removes your timetable, notes, tasks, habits, calendar events and tracking logs from this app. Your export and automatic backups are kept. Continue?", parent=self):
            return
        DATA.clear()
        DATA.update(json.loads(json.dumps(DEFAULTS)))
        save_data()
        self.show_page("Dashboard")

    def clear_backups(self):
        folder = Path(DATA.get("backup_dir") or BACKUP_DIR)
        if not folder.exists():
            messagebox.showinfo("No backups", "There are no automatic backups in the selected folder.", parent=self)
            return
        if not messagebox.askyesno("Clear automatic backups", "Permanently delete DailyFit automatic backup files in the selected backup folder?", parent=self):
            return
        try:
            for path in folder.glob("DailyFit-*.json"):
                path.unlink()
            messagebox.showinfo("Backups cleared", "Automatic backup files were removed.", parent=self)
        except OSError as exc:
            messagebox.showerror("Could not clear backups", str(exc), parent=self)

    def show_open_source_notices(self):
        bundle_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        notice_path = bundle_dir / "THIRD_PARTY_NOTICES.md"
        try:
            content = notice_path.read_text(encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Notices unavailable", str(exc), parent=self)
            return
        for license_name in ("COPYING.LGPL", "PILLOW-LICENSE.txt"):
            try:
                license_text = (bundle_dir / license_name).read_text(encoding="utf-8")
            except OSError:
                continue
            content += f"\n\n{'=' * 72}\n\n{license_name}\n\n{license_text}"
        window = tk.Toplevel(self)
        window.title(f"DailyFit v{APP_VERSION} • Open-source notices")
        window.configure(bg=self.theme["bg"])
        window.geometry("720x540")
        frame = tk.Frame(window, bg=self.theme["bg"])
        frame.pack(fill="both", expand=True, padx=12, pady=12)
        text = tk.Text(frame, wrap="word", bg=self.theme["panel"], fg=self.theme["fg"],
                       relief="flat", padx=12, pady=10, font=("Segoe UI", 10))
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.insert("1.0", content)
        text.configure(state="disabled")

    def save_repo(self):
        repo = self.repo_var.get().strip()
        if repo and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            messagebox.showerror("Repository format", "Enter it like username/DailyFit.", parent=self)
            return
        DATA["github_repo"] = repo
        save_data()
        messagebox.showinfo("Saved", "Update repository saved.", parent=self)

    def save_update_preferences(self):
        channel = self.update_channel_var.get().strip().casefold()
        if channel not in {"stable", "preview"}:
            messagebox.showerror("Update channel", "Choose stable or preview.", parent=self)
            return
        enabled = bool(self.update_checks_var.get())
        DATA["update_checks_enabled"] = enabled
        DATA["update_channel"] = channel
        save_data()
        if not enabled:
            if self.update_timer_id is not None:
                try:
                    self.after_cancel(self.update_timer_id)
                except tk.TclError:
                    pass
                self.update_timer_id = None
        elif not self.safe_mode:
            self.check_for_updates(silent=True, automatic=True)
            if self.update_timer_id is None:
                self.update_timer_id = self.after(6 * 60 * 60 * 1000, self.periodic_update_check)
        messagebox.showinfo("Update settings saved", "Automatic update checks are " +
                            ("on." if enabled else "off. Manual checks remain available."), parent=self)

    def show_update_history(self):
        history = DATA.get("update_history", [])
        if not isinstance(history, list) or not history:
            messagebox.showinfo("Update history", f"DailyFit v{APP_VERSION} is installed. No completed in-app updates are recorded yet.", parent=self)
            return
        rows = [item for item in reversed(history[-20:]) if isinstance(item, dict)]
        window = tk.Toplevel(self)
        window.title("Installed update history")
        window.geometry("760x460")
        window.configure(bg=self.theme["bg"])
        left = tk.Frame(window, bg=self.theme["bg"])
        left.pack(side="left", fill="y", padx=(14, 5), pady=14)
        listing = tk.Listbox(left, width=28, exportselection=False, bg=self.theme["panel"], fg=self.theme["fg"], relief="flat")
        listing.pack(fill="both", expand=True)
        right = tk.Frame(window, bg=self.theme["bg"])
        right.pack(side="left", fill="both", expand=True, padx=(5, 14), pady=14)
        text = tk.Text(right, wrap="word", bg=self.theme["panel"], fg=self.theme["fg"], relief="flat", padx=12, pady=10)
        text.pack(fill="both", expand=True)
        for item in rows:
            listing.insert("end", f"v{item.get('version', 'unknown')} · {item.get('installed_at', 'date unavailable')}")

        def show_selected(_event=None):
            selected = listing.curselection()
            if not selected:
                return
            item = rows[selected[0]]
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("1.0", str(item.get("notes", "No release notes were saved for this version.")))
            text.configure(state="disabled")

        listing.bind("<<ListboxSelect>>", show_selected)
        if rows:
            listing.selection_set(0)
            show_selected()
        self.button(window, "Close", window.destroy).pack(anchor="e", padx=14, pady=(0, 12))

    def enable_startup(self):
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            messagebox.showinfo("Build required", "Windows startup is enabled after installing the packaged EXE.",
                                parent=self)
            return
        try:
            import winreg
            command = f'"{sys.executable}" --background'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "DailyFit", 0, winreg.REG_SZ, command)
            DATA["startup_enabled"] = True
            save_data()
            messagebox.showinfo("Startup enabled", "DailyFit will start when you sign in to Windows.",
                                parent=self)
        except OSError as exc:
            messagebox.showerror("Startup error", str(exc), parent=self)

    def disable_startup(self):
        if sys.platform != "win32":
            return
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, "DailyFit")
                except FileNotFoundError:
                    pass
            DATA["startup_enabled"] = False
            save_data()
            messagebox.showinfo("Startup disabled", "DailyFit will no longer start automatically.",
                                parent=self)
        except OSError as exc:
            messagebox.showerror("Startup error", str(exc), parent=self)

    def start_tray_icon(self):
        try:
            import pystray
            from PIL import Image
            with Image.open(resource_path("DailyFit.png")) as logo:
                icon_image = logo.convert("RGBA")
            menu = pystray.Menu(
                pystray.MenuItem("Open DailyFit", self._open_from_tray, default=True),
                pystray.MenuItem("Quit DailyFit", self._quit_from_tray),
            )
            self.tray_icon = pystray.Icon("DailyFit", icon_image, "DailyFit", menu)
            self.tray_thread = threading.Thread(target=self.tray_icon.run, daemon=True)
            self.tray_thread.start()
            self.tray_ready = True
        except Exception as exc:
            self.tray_icon = None
            self.tray_ready = False
            self.tray_error = str(exc)

    def _open_from_tray(self, _icon, _item):
        try:
            self.after(0, self.restore_from_tray)
        except tk.TclError:
            pass

    def _quit_from_tray(self, _icon, _item):
        if self._closing_app:
            return
        try:
            self.after(0, lambda: self.exit_app(confirm=False))
        except tk.TclError:
            pass

    def restore_from_tray(self):
        try:
            self.deiconify()
            self.state("normal")
            self.lift()
            self.focus_force()
        except tk.TclError:
            pass

    def hide_to_tray(self):
        if self.notes_dirty or self.schedule_dirty:
            if not messagebox.askyesno("Unsaved changes", "Save your open note or timetable before hiding DailyFit?", parent=self):
                # Keep unsaved edits in memory while DailyFit stays open in the tray.
                self._save_window_geometry()
                self._hide_main_window()
                return
            if self.current_page == "Notes" and self.notes_dirty:
                self.save_notes()
                if self.notes_dirty:
                    return
            if self.current_page == "Timetable" and self.schedule_dirty:
                self.save_schedule()
                if self.schedule_dirty:
                    return
        self._save_window_geometry()
        self._hide_main_window()

    def _hide_main_window(self):
        if self.tray_ready:
            self.withdraw()
        else:
            # Leave a taskbar button available if the notification-area icon could not start.
            self.iconify()
            messagebox.showwarning(
                "Tray icon unavailable",
                "DailyFit could not start its notification-area icon, so it remains on the taskbar.",
                parent=self,
            )

    def _save_window_geometry(self):
        try:
            DATA["window_geometry"] = self.geometry()
            save_data()
        except tk.TclError:
            pass

    def exit_app(self, confirm=True):
        if confirm and not messagebox.askyesno("Exit DailyFit", "Exit completely? Timetable reminders will stop until reopened.", parent=self):
            return
        if self.notes_dirty or self.schedule_dirty:
            if self.state() == "withdrawn":
                self.restore_from_tray()
            choice = messagebox.askyesnocancel("Unsaved changes", "Save your open note or timetable before exiting?", parent=self)
            if choice is None:
                return
            if choice:
                if self.current_page == "Notes" and self.notes_dirty:
                    self.save_notes()
                    if self.notes_dirty:
                        return
                if self.current_page == "Timetable" and self.schedule_dirty:
                    self.save_schedule()
                    if self.schedule_dirty:
                        return
        self._save_window_geometry()
        self._closing_app = True
        if self.tray_icon and self.tray_ready:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.destroy()

    def show_notification(self, title, message, sound=True):
        history = DATA.setdefault("reminder_history", [])
        if not isinstance(history, list):
            history = DATA["reminder_history"] = []
        history.append({"at": datetime.now().isoformat(timespec="seconds"),
                        "title": str(title)[:120], "message": str(message)[:400]})
        DATA["reminder_history"] = history[-500:]
        save_data()
        try:
            from winotify import Notification, audio
            toast = Notification(app_id="DailyFit", title=title, msg=message, duration="short")
            if sound:
                try:
                    toast.set_audio(audio.Default, loop=False)
                except Exception:
                    pass
            toast.show()
        except Exception:
            try:
                self.bell()
            except Exception:
                pass
            # Small non-modal popup rather than a blocking message box.
            try:
                popup = tk.Toplevel(self)
                popup.title(title)
                popup.configure(bg=self.theme["panel"])
                popup.attributes("-topmost", True)
                tk.Label(popup, text=title, bg=self.theme["panel"], fg=self.theme["fg"],
                         font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
                tk.Label(popup, text=message, bg=self.theme["panel"], fg=self.theme["fg"],
                         wraplength=300, justify="left").pack(anchor="w", padx=14, pady=(0, 12))
                popup.after(7000, popup.destroy)
            except tk.TclError:
                pass

    def announce_period_soon(self, activity):
        lead = max(0, min(60, int(DATA.get("period_alert_minutes", 5) or 0)))
        when = "begins now" if lead == 0 else f"begins in {lead} minutes"
        message = f"{activity} {when}. Be ready."
        title = "DailyFit • Period starting now" if lead == 0 else f"DailyFit • Period in {lead} minutes"
        self.show_notification(title, message, sound=False)
        if DATA.get("period_sound_enabled", True):
            try:
                import winsound
                sound_path = DATA.get("period_sound_path", "")
                if sound_path and Path(sound_path).is_file():
                    winsound.PlaySound(sound_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                else:
                    winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
            except (ImportError, RuntimeError, OSError):
                try:
                    self.bell()
                except tk.TclError:
                    pass
        if DATA.get("period_voice_enabled", True):
            try:
                spoken_activity = re.sub(r"\s+", " ", str(activity)).strip()[:80]
                spoken_text = f"{spoken_activity}. It {when}. Be ready."
                powershell_text = spoken_text.replace("'", "''")
                rate = max(-10, min(10, int(DATA.get("period_voice_rate", 0) or 0)))
                volume = max(0, min(100, int(DATA.get("period_voice_volume", 100) or 0)))
                command = (
                    "$voice = New-Object -ComObject SAPI.SpVoice; "
                    f"$voice.Rate = {rate}; $voice.Volume = {volume}; "
                    f"$voice.Speak('{powershell_text}') | Out-Null"
                )
                subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", command],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, ValueError, TypeError):
                pass

    def reminder_tick(self):
        try:
            now = datetime.now()
            if DATA.get("reminders_enabled", True) and not self.is_quiet_now(now):
                snoozes = DATA.setdefault("reminder_snoozes", {})
                if isinstance(snoozes, dict):
                    for key, value in list(snoozes.items()):
                        try:
                            if datetime.fromisoformat(str(value)) < now - timedelta(days=7):
                                snoozes.pop(key, None)
                        except (TypeError, ValueError):
                            snoozes.pop(key, None)
                current = now.strftime("%H:%M")
                lead = max(0, min(60, int(DATA.get("period_alert_minutes", 5) or 0)))
                lead_clock = (now + timedelta(minutes=lead)).strftime("%H:%M")
                key, _title = self.active_mode()
                schedule = self.get_schedule(key)
                for clock, activity in schedule:
                    event_id = f"{now.date().isoformat()}_{key}_{clock}"
                    lead_id = f"{event_id}_{lead}m"
                    if (clock == lead_clock and lead_id not in self.reminded
                            and DATA.get("schedule_alerts", {}).get(activity, True)):
                        self.reminded.add(lead_id)
                        self.announce_period_soon(activity)
                    if clock == current and event_id not in self.reminded:
                        self.reminded.add(event_id)
                        self.show_notification("DailyFit • Next session", f"Your next session: {activity}")
                for task in DATA.get("tasks", []):
                    if not isinstance(task, dict):
                        continue
                    snooze_id = f"task_snooze_{task.get('id', '')}"
                    if task.get("status") == "Done" or task.get("archived"):
                        DATA.setdefault("reminder_snoozes", {}).pop(snooze_id, None)
                        continue
                    snooze_text = DATA.setdefault("reminder_snoozes", {}).get(snooze_id)
                    if snooze_text:
                        try:
                            snooze_at = datetime.fromisoformat(str(snooze_text))
                        except (TypeError, ValueError):
                            DATA["reminder_snoozes"].pop(snooze_id, None)
                            snooze_at = None
                        if snooze_at and now >= snooze_at:
                            DATA["reminder_snoozes"].pop(snooze_id, None)
                            if snooze_id not in self.reminded:
                                self.reminded.add(snooze_id)
                                self.show_notification("DailyFit • Task reminder", task.get("title", "A task is waiting."))
                            continue
                        if snooze_at:
                            continue
                    reminder_id = f"task_{task.get('id')}_{day_key()}"
                    if (task.get("due") == day_key()
                            and task.get("reminder_time") == current and reminder_id not in self.reminded):
                        self.reminded.add(reminder_id)
                        self.show_notification("DailyFit • Task due", task.get("title", "A task is due today."))
                for note in DATA.get("notes_entries", []):
                    reminder_id = f"note_{note.get('id')}_{day_key()}"
                    if note.get("due") == day_key() and current == "09:00" and reminder_id not in self.reminded:
                        self.reminded.add(reminder_id)
                        self.show_notification("DailyFit • Note due", note.get("title", "A note is due today."))
                today_habits = DATA.get("habit_logs", {}).get(day_key(), {})
                for habit in DATA.get("habits", []):
                    if not isinstance(habit, dict) or not habit.get("active", True):
                        continue
                    habit_id = str(habit.get("id", ""))
                    habit_reminder = DATA.get("habit_reminders", {}).get(habit_id)
                    reminder_id = f"habit_{habit_id}_{day_key()}"
                    if (habit_reminder == current and not today_habits.get(habit_id)
                            and reminder_id not in self.reminded):
                        self.reminded.add(reminder_id)
                        self.show_notification("DailyFit • Habit reminder", f"Optional reminder: {habit.get('name', 'check your habit')}")
                self.remind_calendar_events(now, current)
                if (DATA.get("wellness_enabled", True)
                        and DATA.get("exercise_reminder_enabled")
                        and DATA.get("exercise_reminder_time") == current):
                    movement_id = f"movement_{day_key()}"
                    if movement_id not in self.reminded:
                        self.reminded.add(movement_id)
                        self.show_notification("DailyFit • Optional", "If it feels right, take a gentle movement break.")
                self.remind_wellness(now)
            # Keep memory bounded.
            if len(self.reminded) > 100:
                self.reminded.clear()
        except Exception:
            pass
        self.after(15000, self.reminder_tick)

    def show_reminder_history(self):
        rows = DATA.get("reminder_history", [])
        if not isinstance(rows, list) or not rows:
            messagebox.showinfo("Reminder history", "No reminders have been recorded yet.", parent=self)
            return
        window = tk.Toplevel(self)
        window.title("Recent reminders")
        window.geometry("620x440")
        window.configure(bg=self.theme["bg"])
        frame = tk.Frame(window, bg=self.theme["bg"])
        frame.pack(fill="both", expand=True, padx=14, pady=14)
        listing = tk.Listbox(frame, bg=self.theme["panel"], fg=self.theme["fg"],
                             selectbackground=self.theme["accent"], relief="flat", height=18)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for item in reversed(rows[-200:]):
            if isinstance(item, dict):
                listing.insert("end", f"{item.get('at', '')} · {item.get('title', 'Reminder')} — {item.get('message', '')}")
        self.button(window, "Close", window.destroy).pack(anchor="e", padx=14, pady=(0, 12))

    def clear_reminder_history(self):
        if not DATA.get("reminder_history"):
            messagebox.showinfo("Reminder history", "There is no reminder history to clear.", parent=self)
            return
        if not messagebox.askyesno("Clear reminder history", "Remove the locally saved list of recent notifications? This does not change tasks or reminders.", parent=self):
            return
        DATA["reminder_history"] = []
        save_data()
        messagebox.showinfo("Reminder history cleared", "The recent notification list was removed.", parent=self)

    def is_quiet_now(self, now):
        quiet = DATA.get("quiet_hours", {})
        if not quiet.get("enabled"):
            return False
        try:
            current = now.strftime("%H:%M")
            start, end = quiet.get("start", "21:00"), quiet.get("end", "07:00")
            return start <= current < end if start < end else (current >= start or current < end)
        except (TypeError, ValueError):
            return False

    def remind_calendar_events(self, now, current):
        for event in DATA.get("calendar_events", []):
            try:
                start = date.fromisoformat(event.get("date", ""))
                repeat = event.get("repeat", "Never")
                today = now.date()
                matches = today == start
                if repeat == "Daily":
                    matches = today >= start
                elif repeat == "Weekly":
                    matches = today >= start and today.weekday() == start.weekday()
                elif repeat == "Monthly":
                    matches = today >= start and today.day == start.day
                elif repeat == "Yearly":
                    matches = today >= start and (today.month, today.day) == (start.month, start.day)
                if today.isoformat() in event.get("exceptions", []):
                    matches = False
                if not matches or not event.get("reminder_minutes"):
                    continue
                event_time = event.get("time") or "09:00"
                target = datetime.combine(today, datetime.strptime(event_time, "%H:%M").time())
                trigger = target - timedelta(minutes=int(event.get("reminder_minutes", 0)))
                reminder_id = f"event_{event.get('id')}_{today.isoformat()}"
                if current == trigger.strftime("%H:%M") and reminder_id not in self.reminded:
                    self.reminded.add(reminder_id)
                    self.show_notification("DailyFit • Event", event.get("title", "Upcoming event"))
            except (ValueError, TypeError):
                continue

    def remind_wellness(self, now):
        if not DATA.get("wellness_enabled", True) or not (8 <= now.hour < 20):
            return
        reminders = []
        if DATA.get("water_reminders_enabled"):
            reminders.append("Water reminder")
        if DATA.get("break_reminders_enabled"):
            reminders.append("Break reminder")
        if not reminders:
            return
        last_text = DATA.get("last_wellness_reminder", "")
        try:
            last = datetime.fromisoformat(last_text) if last_text else None
        except ValueError:
            last = None
        if last and (now - last).total_seconds() < 90 * 60:
            return
        # Keep reminders user-controlled and gentle: at most one combined prompt every 90 minutes.
        if now.minute == 0:
            DATA["last_wellness_reminder"] = now.isoformat(timespec="minutes")
            save_data()
            self.show_notification("DailyFit • Optional", "Take a screen break or drink water if you want.")

    def periodic_update_check(self):
        self.update_timer_id = None
        if self.safe_mode or not DATA.get("update_checks_enabled", True):
            return
        self.check_for_updates(silent=True, automatic=True)
        self.update_timer_id = self.after(6 * 60 * 60 * 1000, self.periodic_update_check)

    def check_for_updates(self, silent=False, automatic=False):
        if automatic and (self.safe_mode or not DATA.get("update_checks_enabled", True)):
            return
        repo = DATA.get("github_repo", "").strip()
        if not repo:
            if not silent:
                messagebox.showinfo("Update setup", "Add your public GitHub repository in Settings first.", parent=self)
            return
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            if not silent:
                messagebox.showerror("Repository", "The repository must look like username/repository.", parent=self)
            return

        def worker():
            try:
                channel = DATA.get("update_channel", "stable")
                endpoint = (f"https://api.github.com/repos/{repo}/releases?per_page=20"
                            if channel == "preview" else
                            f"https://api.github.com/repos/{repo}/releases/latest")
                req = urllib.request.Request(endpoint, headers={
                    "Accept": "application/vnd.github+json", "User-Agent": "DailyFit-Updater"
                })
                with urllib.request.urlopen(req, timeout=15) as response:
                    release = json.loads(response.read(1_000_001).decode("utf-8"))
                if channel == "preview":
                    if not isinstance(release, list):
                        raise ValueError("GitHub returned an invalid release list.")
                    published = [item for item in release if isinstance(item, dict) and not item.get("draft")]
                    previews = [item for item in published if item.get("prerelease")]
                    release = max(previews or published, key=lambda item: str(item.get("published_at", "")), default=None)
                if not isinstance(release, dict):
                    raise ValueError("GitHub returned an invalid release record.")
                raw_tag = str(release.get("tag_name", ""))
                latest = version_tuple(raw_tag)
                installed = version_tuple(APP_VERSION)
                tag = raw_tag.lstrip("vV")
                if latest <= installed:
                    result = ("current", tag)
                else:
                    assets = {a.get("name"): a for a in release.get("assets", []) if isinstance(a, dict)}
                    exe_asset = assets.get("DailyFit.exe", {})
                    hash_asset = assets.get("DailyFit.exe.sha256", {})
                    exe_url = exe_asset.get("browser_download_url")
                    hash_url = hash_asset.get("browser_download_url")
                    try:
                        download_size = max(0, min(256 * 1024 * 1024, int(exe_asset.get("size", 0))))
                    except (TypeError, ValueError, OverflowError):
                        download_size = 0
                    release_notes = str(release.get("body", "")).strip()[:4000]
                    if not exe_url or not hash_url:
                        result = ("missing_assets", tag)
                    else:
                        result = ("available", tag, exe_url, hash_url, release_notes, download_size)
            except Exception as exc:
                result = ("error", str(exc))
            try:
                self.after(0, lambda: self.handle_update_result(result, silent, automatic))
            except tk.TclError:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def handle_update_result(self, result, silent, automatic=False):
        if automatic and (self.safe_mode or not DATA.get("update_checks_enabled", True)):
            return
        status = result[0]
        if status == "current":
            if not silent:
                messagebox.showinfo("DailyFit is up to date", f"You have v{APP_VERSION}. Latest is v{result[1]}.", parent=self)
        elif status == "missing_assets":
            if not silent:
                messagebox.showwarning("Release not ready",
                    f"GitHub has release {result[1]}, but it does not contain the EXE and SHA-256 files yet.", parent=self)
        elif status == "available":
            download_size = result[5] if len(result) > 5 else 0
            size_text = f"Download size: {download_size / (1024 * 1024):.1f} MB.\n\n" if download_size else ""
            if not getattr(sys, "frozen", False) or sys.platform != "win32":
                if not silent:
                    messagebox.showinfo("Update available",
                        f"Version {result[1]} is available. {size_text}Install the Windows EXE build to enable one-click self-updating.\n\n{result[4]}", parent=self)
                return
            prompt = (f"DailyFit v{result[1]} is available. {size_text}Download and install it now?\n\n"
                      f"The app will keep a copy of the current EXE and restore it if the replacement fails.\n\n{result[4]}")
            # Even background checks must ask before downloading or replacing the EXE.
            if not messagebox.askyesno("Update available", prompt, parent=self):
                return
            self.download_and_apply_update(result[1], result[2], result[3], result[4])
        elif status == "error" and not silent:
            messagebox.showerror("Update check failed", result[1], parent=self)

    def show_pending_release_notes(self):
        notes = str(DATA.get("pending_release_notes", "")).strip()
        version = str(DATA.get("pending_release_version", ""))
        DATA["pending_release_notes"] = ""
        DATA["pending_release_version"] = ""
        if version and version == APP_VERSION:
            history = DATA.get("update_history", [])
            if not isinstance(history, list):
                history = []
            if not any(isinstance(item, dict) and item.get("version") == version for item in history):
                history.append({"version": version, "installed_at": datetime.now().isoformat(timespec="minutes"),
                                "notes": notes[:4000]})
            DATA["update_history"] = history[-50:]
        save_data()
        if notes and version == APP_VERSION:
            messagebox.showinfo(f"DailyFit v{version} update notes", notes, parent=self)

    def download_and_apply_update(self, tag, exe_url, hash_url, release_notes=""):
        if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?", str(tag)):
            messagebox.showerror("Update version", "The release version is invalid.", parent=self)
            return
        current_exe = Path(sys.executable).resolve()
        if not current_exe.is_file():
            messagebox.showerror("Update failed", "Could not locate the installed EXE.", parent=self)
            return
        cancel_event = threading.Event()
        self.update_cancel_event = cancel_event
        dialog = tk.Toplevel(self)
        dialog.title("Updating DailyFit")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", cancel_event.set)
        panel = tk.Frame(dialog, bg=self.theme["panel"], padx=20, pady=18)
        panel.pack(fill="both", expand=True)
        status = tk.Label(panel, text="Preparing GitHub download…", bg=self.theme["panel"],
                          fg=self.theme["fg"], anchor="w", width=52)
        status.pack(fill="x", pady=(0, 8))
        progress = ttk.Progressbar(panel, mode="determinate", maximum=100, length=380)
        progress.pack(fill="x", pady=(0, 10))
        cancel_button = tk.Button(panel, text="Cancel download", command=cancel_event.set,
                                  bg=self.theme["panel2"], fg=self.theme["fg"], relief="flat", padx=10, pady=6)
        cancel_button.pack(anchor="e")

        def show_progress(message, percent=None):
            def update():
                if not dialog.winfo_exists():
                    return
                status.config(text=message)
                if percent is None:
                    if str(progress.cget("mode")) != "indeterminate":
                        progress.configure(mode="indeterminate")
                        progress.start(10)
                else:
                    if str(progress.cget("mode")) == "indeterminate":
                        progress.stop()
                        progress.configure(mode="determinate")
                    progress["value"] = percent
            try:
                self.after(0, update)
            except tk.TclError:
                pass

        def finish_download(result):
            if dialog.winfo_exists():
                dialog.destroy()
            if result[0] == "cancelled":
                return
            if result[0] == "error":
                messagebox.showerror("Update failed", result[1], parent=self)
                return
            staged_path = Path(result[1])
            try:
                DATA["pending_release_version"] = tag
                DATA["pending_release_notes"] = str(release_notes).strip()[:4000]
                save_data()
                backup_exe = current_exe.with_name(current_exe.stem + ".previous" + current_exe.suffix)
                ps_quote = lambda value: "'" + str(value).replace("'", "''") + "'"
                failure_file = APP_DIR / "update_failure.txt"
                script = (
                    "$ErrorActionPreference='Stop'\n"
                    f"$src={ps_quote(staged_path)}; $dst={ps_quote(current_exe)}; "
                    f"$bak={ps_quote(backup_exe)}; $failure={ps_quote(failure_file)}\n"
                    "Start-Sleep -Seconds 2\n"
                    "$done=$false; $swapped=$false\n"
                    "for($i=0; $i -lt 25 -and -not $done; $i++){\n"
                    "  try {\n"
                    "    if((Test-Path -LiteralPath $dst) -and -not $swapped){ Copy-Item -LiteralPath $dst -Destination $bak -Force }\n"
                    "    Move-Item -LiteralPath $src -Destination $dst -Force\n"
                    "    $swapped=$true\n"
                    "    $p=Start-Process -FilePath $dst -PassThru\n"
                    "    Start-Sleep -Seconds 3\n"
                    "    if($p.HasExited){ throw 'The updated app exited during startup.' }\n"
                    "    Remove-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue\n"
                    "    Remove-Item -LiteralPath $failure -Force -ErrorAction SilentlyContinue\n"
                    "    $done=$true\n"
                    "  } catch {\n"
                    "    if($swapped -and (Test-Path -LiteralPath $bak)){ "
                    "Copy-Item -LiteralPath $bak -Destination $dst -Force; "
                    "Start-Process -FilePath $dst -ErrorAction SilentlyContinue; "
                    "[IO.File]::WriteAllText($failure, $_.Exception.Message); exit 1 }\n"
                    "    Start-Sleep -Seconds 1\n"
                    "  }\n"
                    "}\n"
                    "if(-not $done){ if((Test-Path -LiteralPath $bak) -and -not (Test-Path -LiteralPath $dst)){ Move-Item -LiteralPath $bak -Destination $dst -Force }; "
                    "[IO.File]::WriteAllText($failure, 'Could not replace the app; the previous version remains installed.'); "
                    "if(Test-Path -LiteralPath $dst){ Start-Process -FilePath $dst -ErrorAction SilentlyContinue }; exit 1 }\n"
                    "Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue\n"
                )
                encoded = __import__("base64").b64encode(script.encode("utf-16le")).decode("ascii")
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
                subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                  "-EncodedCommand", encoded], creationflags=flags, close_fds=True)
                self.destroy()
            except Exception as exc:
                staged_path.unlink(missing_ok=True)
                messagebox.showerror("Update failed", str(exc), parent=self)

        def worker():
            staged_path = None
            try:
                headers = {"User-Agent": "DailyFit-Updater"}
                allowed_hosts = {"github.com", "release-assets.githubusercontent.com"}
                def request(url):
                    parsed = urlparse(str(url))
                    if parsed.scheme != "https" or parsed.hostname not in allowed_hosts:
                        raise ValueError("Update files must be downloaded from GitHub over HTTPS.")
                    req = urllib.request.Request(url, headers=headers)
                    return urllib.request.urlopen(req, timeout=30)
                show_progress("Verifying the published checksum…", None)
                with request(hash_url) as response:
                    if urlparse(response.geturl()).hostname not in allowed_hosts:
                        raise ValueError("The checksum download left the approved GitHub hosts.")
                    expected_text = response.read(4097).decode("utf-8").strip()
                expected_hash = expected_text.split()[0].lower() if expected_text else ""
                if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
                    raise ValueError("The release checksum file is invalid.")
                if cancel_event.is_set():
                    self.after(0, lambda: finish_download(("cancelled",)))
                    return
                digest = hashlib.sha256()
                with request(exe_url) as response:
                    if urlparse(response.geturl()).hostname not in allowed_hosts:
                        raise ValueError("The app download left the approved GitHub hosts.")
                    try:
                        total = int(response.headers.get("Content-Length", "0"))
                    except ValueError:
                        total = 0
                    if total > 256 * 1024 * 1024:
                        raise ValueError("The update file is larger than the allowed 256 MB limit.")
                    with tempfile.NamedTemporaryFile(prefix="DailyFit-update-", suffix=".exe", delete=False) as target:
                        staged_path = Path(target.name)
                        downloaded = 0
                        while True:
                            if cancel_event.is_set():
                                staged_path.unlink(missing_ok=True)
                                show_progress("Download cancelled.", 0)
                                self.after(0, lambda: finish_download(("cancelled",)))
                                return
                            chunk = response.read(64 * 1024)
                            if not chunk:
                                break
                            downloaded += len(chunk)
                            if downloaded > 256 * 1024 * 1024:
                                raise ValueError("The update file is larger than the allowed 256 MB limit.")
                            digest.update(chunk)
                            target.write(chunk)
                            pct = min(100, int(downloaded * 100 / total)) if total > 0 else None
                            show_progress(f"Downloading DailyFit… {downloaded // (1024 * 1024)} MB", pct)
                if cancel_event.is_set():
                    staged_path.unlink(missing_ok=True)
                    self.after(0, lambda: finish_download(("cancelled",)))
                    return
                if digest.hexdigest() != expected_hash:
                    raise ValueError("The downloaded update failed its SHA-256 check.")
                show_progress("Download verified. Preparing a rollback copy…", 100)
                self.after(0, lambda: finish_download(("ready", str(staged_path))))
            except Exception as exc:
                if staged_path:
                    staged_path.unlink(missing_ok=True)
                try:
                    self.after(0, lambda error=str(exc): finish_download(("error", error)))
                except tk.TclError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

_INSTANCE_MUTEX = None

def allow_single_instance():
    """Keep one tray process per Windows logon session and focus it on repeat launch."""
    global _INSTANCE_MUTEX
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        enum_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.EnumWindows.argtypes = [enum_type, ctypes.c_void_p]
        _INSTANCE_MUTEX = kernel32.CreateMutexW(None, False, "Local\\DailyFit.DesktopApp.Singleton")
        if not _INSTANCE_MUTEX or ctypes.get_last_error() != 183:
            return True

        found = {"hwnd": None}
        def visit(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value.startswith("DailyFit  •  v"):
                found["hwnd"] = hwnd
                return False
            return True
        callback = enum_type(visit)
        user32.EnumWindows(callback, 0)
        hwnd = found["hwnd"]
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        kernel32.CloseHandle(_INSTANCE_MUTEX)
        _INSTANCE_MUTEX = None
        return False
    except (AttributeError, OSError, TypeError):
        return True


def run_self_test():
    """A no-window check used by the Windows build workflow and support staff."""
    version_tuple(APP_VERSION)
    missing_assets = [name for name in ("DailyFit.ico", "DailyFit.png", "THIRD_PARTY_NOTICES.md",
                                        "COPYING.LGPL", "PILLOW-LICENSE.txt")
                      if not resource_path(name).is_file()]
    if missing_assets:
        raise RuntimeError("Missing bundled assets: " + ", ".join(missing_assets))
    for key in ("weekday_schedule", "home_schedule", "weekend_schedule", "holiday_schedule"):
        parse_schedule(DEFAULTS[key], include_duration=True)
    suggested_plan_text = " ".join(activity for key in ("weekday_schedule", "home_schedule", "weekend_schedule", "holiday_schedule")
                                     for line in DEFAULTS[key] for activity in line.split("|", 1)[-1:]).casefold()
    if "taekwondo" in suggested_plan_text or "exercise" in suggested_plan_text:
        raise RuntimeError("The suggested starter timetable must not add exercise activities.")
    if not isinstance(DATA, dict):
        raise RuntimeError("Saved data did not load as a JSON object.")
    if not DATA.get("weekday_schedule") or not DATA.get("activities"):
        raise RuntimeError("Required starter settings are missing.")
    print(f"DailyFit {APP_VERSION}: startup checks passed; {len(DATA.get('tasks', []))} tasks, "
          f"{len(DATA.get('notes_entries', []))} notes, and bundled assets available.")

if __name__ == "__main__":
    if "--self-test" in sys.argv:
        run_self_test()
    elif allow_single_instance():
        app = DailyFit()
        app.mainloop()

