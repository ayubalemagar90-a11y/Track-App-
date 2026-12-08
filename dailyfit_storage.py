"""Small, dependency-free persistence helpers for DailyFit's local JSON data."""
from __future__ import annotations

import copy
import json
import math
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2

_RECORD_FIELD_TYPES: dict[str, dict[str, Any]] = {
    "tasks": {"id": str, "title": str, "due": str, "subject": str, "priority": str,
              "status": str, "subtasks": list, "tags": str, "reminder_time": str,
              "repeat": str, "repeat_spawned": bool, "archived": bool},
    "task_templates": {"title": str, "subject": str, "priority": str},
    "habits": {"id": str, "name": str, "days": list, "active": bool},
    "calendar_events": {"id": str, "title": str, "date": str, "time": str,
                        "description": str, "all_day": bool, "repeat": str,
                        "reminder_minutes": int, "color": str},
    "notes_entries": {"id": str, "title": str, "category": str, "tags": str,
                       "body": str, "date": str, "due": str, "pinned": bool, "archived": bool},
    "daily_goals": {"id": str, "title": str, "date": str, "done": bool},
    "weekly_goals": {"id": str, "title": str, "week": str, "done": bool},
    "study_chapters": {"id": str, "subject": str, "title": str, "done": bool},
    "exam_results": {"id": str, "title": str, "subject": str, "date": str, "score": float, "maximum": float},
    "counter_history": {"date": str, "time": str, "name": str, "delta": int, "before": int, "after": int},
}
_STRING_LIST_KEYS = {
    "activities", "study_subjects", "weekday_schedule", "home_schedule", "weekend_schedule",
    "holiday_schedule", "school_closures", "dashboard_order", "completed_schedule",
}


def _matches_type(value: Any, expected: type) -> bool:
    if expected is float:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(float(value))
        except (OverflowError, ValueError):
            return False
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, expected)


def _quarantine(data: dict[str, Any], key: str, value: Any, reason: str) -> None:
    """Keep invalid saved values for recovery instead of silently discarding them."""
    if "recovery_quarantine" not in data or not isinstance(data["recovery_quarantine"], list):
        data["recovery_quarantine"] = []
    data["recovery_quarantine"].append({"key": key, "reason": reason, "value": value})


def merge_and_validate(defaults: dict[str, Any], raw: Any) -> dict[str, Any]:
    """Fill missing settings and quarantine malformed known fields/records.

    Unknown keys are retained for forward compatibility. Invalid values are copied
    into ``recovery_quarantine`` so a later app version or manual recovery can use them.
    """
    if not isinstance(raw, dict):
        raise ValueError("DailyFit data must contain a JSON object at its top level.")
    result = copy.deepcopy(defaults)
    quarantine: list[dict[str, Any]] = []
    for key, value in raw.items():
        if key not in defaults:
            result[key] = value
            continue
        default = defaults[key]
        valid_type = isinstance(value, type(default))
        if isinstance(default, int) and not isinstance(default, bool):
            valid_type = isinstance(value, int) and not isinstance(value, bool)
        if not valid_type:
            quarantine.append({"key": key, "reason": "unexpected value type", "value": value})
            continue
        if isinstance(default, dict):
            merged = copy.deepcopy(default)
            for child_key, child_value in value.items():
                expected = default.get(child_key, None)
                if child_key in default and not isinstance(child_value, type(expected)):
                    quarantine.append({"key": f"{key}.{child_key}", "reason": "unexpected nested value type",
                                       "value": child_value})
                else:
                    merged[child_key] = child_value
            result[key] = merged
        elif isinstance(default, list):
            # Lists used by the UI are records; preserve malformed entries separately.
            if key in _STRING_LIST_KEYS:
                valid_items = []
                for index, item in enumerate(value):
                    if isinstance(item, str):
                        valid_items.append(item)
                    else:
                        quarantine.append({"key": key, "index": index,
                                           "reason": "list item is not text", "value": item})
                result[key] = valid_items
            elif key in _RECORD_FIELD_TYPES:
                valid_items = []
                for index, item in enumerate(value):
                    if not isinstance(item, dict):
                        quarantine.append({"key": key, "index": index,
                                           "reason": "record is not an object", "value": item})
                        continue
                    record = copy.deepcopy(item)
                    for field, expected in _RECORD_FIELD_TYPES[key].items():
                        if field in record and not _matches_type(record[field], expected):
                            quarantine.append({"key": f"{key}[{index}].{field}",
                                               "reason": "unexpected record field type", "value": record.pop(field)})
                    if key == "tasks" and isinstance(record.get("subtasks"), list):
                        subtasks = []
                        for sub_index, subtask in enumerate(record["subtasks"]):
                            if not isinstance(subtask, dict):
                                quarantine.append({"key": f"tasks[{index}].subtasks[{sub_index}]",
                                                   "reason": "subtask is not an object", "value": subtask})
                                continue
                            clean_subtask = copy.deepcopy(subtask)
                            if "title" in clean_subtask and not isinstance(clean_subtask["title"], str):
                                quarantine.append({"key": f"tasks[{index}].subtasks[{sub_index}].title",
                                                   "reason": "unexpected subtask field type", "value": clean_subtask.pop("title")})
                            if "done" in clean_subtask and not isinstance(clean_subtask["done"], bool):
                                quarantine.append({"key": f"tasks[{index}].subtasks[{sub_index}].done",
                                                   "reason": "unexpected subtask field type", "value": clean_subtask.pop("done")})
                            subtasks.append(clean_subtask)
                        record["subtasks"] = subtasks
                    valid_items.append(record)
                result[key] = valid_items
            else:
                result[key] = value
        else:
            result[key] = value
    existing_quarantine = result.get("recovery_quarantine", [])
    if not isinstance(existing_quarantine, list):
        existing_quarantine = []
    result["recovery_quarantine"] = existing_quarantine + quarantine
    return result


def atomic_save_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON beside the destination, flush it, then atomically replace it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as stream:
            temp_name = stream.name
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except Exception:
        if temp_name:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_json_with_recovery(
    data_file: Path,
    backup_dir: Path,
    defaults: dict[str, Any],
    legacy_file: Path | None = None,
) -> tuple[dict[str, Any], str]:
    """Load saved data, keep a copy before repair, and try local backups if corrupt."""
    data_file, backup_dir = Path(data_file), Path(backup_dir)
    notice = ""
    raw: Any = None
    loaded_from_backup = False
    if data_file.exists():
        try:
            raw = _read_json(data_file)
            if not isinstance(raw, dict):
                raise ValueError("The saved file is not a JSON object.")
        except (OSError, UnicodeError, ValueError) as exc:
            try:
                backup_dir.mkdir(parents=True, exist_ok=True)
                preserved = backup_dir / f"DailyFit-corrupt-{_timestamp()}.json"
                shutil.copy2(data_file, preserved)
            except OSError:
                # A failed preservation is surfaced in the recovery notice; the source
                # remains untouched and recovery continues from any valid backup.
                preserved = None
            notice = "DailyFit could not read its saved data."
            if preserved:
                notice += f" A copy of the unreadable file was kept at {preserved}."
            else:
                notice += " It could not create a safety copy, so the original file was left untouched."
            try:
                candidates = sorted(backup_dir.glob("DailyFit-*.json"),
                                    key=lambda item: item.stat().st_mtime, reverse=True)
            except OSError:
                candidates = []
            for candidate in candidates:
                if candidate == preserved:
                    continue
                try:
                    candidate_data = _read_json(candidate)
                    if isinstance(candidate_data, dict):
                        raw = candidate_data
                        loaded_from_backup = True
                        notice += f" Recovered data from {candidate.name}."
                        break
                except (OSError, UnicodeError, ValueError):
                    continue
            if raw is None:
                raw = {}
                notice += " DailyFit opened with defaults; use the kept copy if you need to recover data manually."
    elif legacy_file and Path(legacy_file).exists():
        try:
            legacy = _read_json(Path(legacy_file))
            raw = {
                "weekday_schedule": [x for x in legacy.get("weekday", "").splitlines() if x.strip()],
                "weekend_schedule": [x for x in legacy.get("weekend", "").splitlines() if x.strip()],
                "notes": legacy.get("notes", ""),
                "counts": legacy.get("counts", {}),
                "school_closures": legacy.get("holidays", []),
            }
            notice = "Older DailyFit data was imported. The original file was left in place."
        except (OSError, UnicodeError, ValueError, AttributeError):
            raw = {}
            notice = "Older DailyFit data could not be read; the original file was left in place."
    else:
        raw = {}

    data = merge_and_validate(defaults, raw)
    if data.get("recovery_quarantine") and not notice:
        notice = f"DailyFit kept {len(data['recovery_quarantine'])} invalid saved value(s) in a recovery area instead of loading them."
    old_version = raw.get("data_schema_version", 0) if isinstance(raw, dict) else 0
    if not isinstance(old_version, int) or isinstance(old_version, bool):
        old_version = 0
    if data_file.exists() and old_version < SCHEMA_VERSION:
        # Preserve the exact original bytes before the first schema migration.
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            migration_copy = backup_dir / f"DailyFit-before-migration-{_timestamp()}.json"
            shutil.copy2(data_file, migration_copy)
            notice = (notice + " " if notice else "") + "A safety copy was saved before updating the data format."
        except OSError as exc:
            notice = (notice + " " if notice else "") + f"Data format migration was skipped because a safety copy failed: {exc}"
            return data, notice
    data["data_schema_version"] = SCHEMA_VERSION
    if loaded_from_backup or (data_file.exists() and old_version < SCHEMA_VERSION):
        atomic_save_json(data_file, data)
    return data, notice
