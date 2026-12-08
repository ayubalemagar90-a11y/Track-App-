# DailyFit

DailyFit is a free Windows routine, study, calendar, and personal-tracking app. It uses local files for personal data and free, open-source packages. It has no ads, paid features, paid APIs, subscriptions, or trial services.

## Features

See [FEATURES.md](FEATURES.md) for the existing feature checklist, [ROADMAP-100.md](ROADMAP-100.md) for items 1–100, and [ROADMAP-300.md](ROADMAP-300.md) for the full status crosswalk of items 101–300.

- Offline Bikram Sambat month, week, and day calendar views with matching Gregorian dates, Nepali or English labels, tithi, festivals, and holiday markers.
- Personal calendar events with descriptions, all-day or timed entries, recurrence, reminders, and school-closure or one-day timetable overrides.
- Separate suggested routines for school, home, weekends, and holidays. Edit, copy, restore, add durations, mark sessions complete, or skip and move an activity for today.
- Dashboard shows the current and next timetable items, with a spoken Windows voice and sound alert five minutes before each scheduled start. Closing the window keeps DailyFit in the notification area; its tray menu can reopen or quit the app.
- Uses the supplied logo for the app window, notification-area icon, and Windows EXE file icon.
- Windows setup installer with a per-user install location, Start menu entry, optional desktop shortcut, upgrade support, and an uninstall choice to keep or remove saved data.
- Premium dark, light, ocean, and automatic themes; custom accent, high contrast, text size, compact/comfortable/spacious layout, English/Nepali navigation and selected labels, and BS/AD/both date display.
- Dashboard cards can be hidden and reordered, and the app can remember which page to open at launch. Ctrl+K opens quick actions.
- Timetable entries can be moved with Ctrl+drag, assigned colors and tags, given individual ready-alert settings, and imported/exported as CSV. Separate plans can be saved for each weekday.
- Period alerts let you choose the lead time, local Windows voice, voice speed and volume, and an optional WAV ringtone. Timetable durations show a progress bar for the current session.
- Task lists with subjects, priorities, due dates, exam countdowns, subtasks, status, search, filters, and local reminders.
- Daily and weekly goals, habit tracking, repeat days, completion history, streaks, and weekly summaries.
- Daily counter history with date navigation and per-counter totals for the selected day, previous 7 days, month-to-date, and all saved time.
- Counter trend chart, best-day and streak summary, CSV export, per-counter units/icons and goals, reversible counter changes, and a customizable water glass (300 mL by default).
- Optional study timer, rest timer, movement log and reminder, mood check-in, reflection, sleep-time notes, and user-controlled water or screen-break reminders.
- Searchable notes with dates, categories, tags, due dates, pinning, bold/italic Markdown shortcuts, duplicates, and archive/restore.
- Export a note as Markdown or text. Task templates and daily/weekly recurring tasks are also included.
- Dark, light, and ocean themes; 12/24-hour display; configurable week start; quiet hours; and Windows startup option.
- Automatic daily backups, manual export/restore, data clearing controls, update notes, and release update checks.
- Study workspace for subjects, chapter completion, exam dates and marks, subject progress, plus today/7-day/month-to-date study summaries.
- Live local clock and exam countdown; mouse-wheel, two-finger touchpad, Page Up/Down, and Ctrl+Home/End scrolling.
- Add, edit, and remove exam countdowns directly; the default Second Terminal countdown follows the next Poush 6, with days, hours, minutes, and seconds.
- Set optional exam start times in 12-hour AM/PM format. New installs use 12-hour time; existing clock preferences are preserved and remain changeable in Settings.
- Spaced topic reviews, offline flashcards, weak-topic task drafts, study-session notes, attempt comparisons, and optional focus-to-break prompts.
- Task risk and dependency tools, priority matrix, capacity what-if preview, and generated weak-topic review tasks.
- Calendar ICS exchange, school closure CSV import, term dates, print view, and repeating-event skips.
- Selective JSON export/restore, backup verification, local integrity checks, opt-in backup cleanup, and notification history.
- Stable/preview updater channels, automatic-check controls, file-size display, SHA-256 validation, and local update history.
- Subject-linked timetable blocks, a lightweight subject-progress chart, editable Ctrl+1…Ctrl+9 page shortcuts, and an optional always-on-top compact study widget.
- Focus timer presets (15, 25, 45, 60 minutes) with optional subject labels saved into study-session history.
- Calendar events can be color-coded, duplicated to another date, and exported as CSV.
- Collapsible sidebar, settings search, all-record local search from Ctrl+K, and Ctrl+1…Ctrl+9 page shortcuts.
- Built-in help, data-recovery notices, validated backup restore, atomic saves, and a privacy-limited diagnostic report that omits personal text.
- Update checks ask before downloading/installing, show download progress, allow cancellation, validate version tags and GitHub HTTPS asset hosts, and keep a rollback copy while the new EXE starts.

New clean installs use a study and personal-planner timetable without exercise activities. Existing saved plans are preserved; DailyFit does not rewrite a user's timetable during a data migration.

## Free Nepali calendar data

The calendar uses `nepdate-core` and `nepdate-patro`, distributed under the MIT License. The data is bundled with the app, so viewing the calendar does not require internet, an account, or an external calendar API. Date conversion covers BS 1901–2199. The current tithi, event, and public-holiday dataset covers BS 2077-01-01 through 2084-08-20. Data outside that Patro range can show the BS/AD date without tithi or event details. The project describes its holiday and tithi information as informational, not an official Government of Nepal calendar. Confirm important school closures with your school or official notices. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Privacy

Notes, tasks, timetable, habits, calendar events, reminder history, and personal logs are stored in `%LOCALAPPDATA%\DailyFit\data.json`. The app does not upload them. Automatic update checks are off on a fresh install; you can turn them on in Settings or check manually. Update checks need an internet connection, while everyday planning and the bundled calendar work offline. The updater downloads a Windows EXE and its SHA-256 checksum. The checksum detects a damaged download; because both files come from the same release, it does not prove who published them.

## Run from source

Install Python 3.11 or newer on Windows, then run:

```powershell
py -m pip install -r requirements.txt
py dailyfit.py
```

To build a local Windows EXE:

```powershell
py -m PyInstaller --noconfirm --clean --onefile --windowed --name DailyFit --icon DailyFit.ico --collect-all winotify --collect-all pystray --collect-all PIL --collect-all nepdate --collect-all nepdate_patro --add-data "DailyFit.ico;." --add-data "DailyFit.png;." --add-data "THIRD_PARTY_NOTICES.md;." --add-data "COPYING.LGPL;." --add-data "PILLOW-LICENSE.txt;." dailyfit.py
```

To package the EXE in the Windows setup installer, install NSIS with `winget install --id NSIS.NSIS`, then from the repository root run:

```powershell
& "C:\Program Files (x86)\NSIS\makensis.exe" DailyFit_Setup.nsi
```

This creates `dist\DailyFit_Setup.exe`. The installer is per-user and does not require administrator access. It stores app files in `%LOCALAPPDATA%\Programs\DailyFit` and keeps personal records in `%LOCALAPPDATA%\DailyFit`.

The published Windows release is a single EXE and does not require Python to be installed. Period voice alerts use the Windows speech voice and follow the app's reminder and quiet-hours settings.

## GitHub release builds and app updates

The public repository's GitHub Actions workflow builds the Windows EXE and setup installer when a release is published, then attaches both files with SHA-256 checksums. The installer uses NSIS, which is open source and free to use. The app and its everyday calendar do not require a paid service.

The installed app defaults its update source to `ayubalemagar90-a11y/Track-App-`. Automatic checks are off until enabled in Settings; when enabled, DailyFit checks at startup and periodically. You can always check manually. Before an update, DailyFit shows the release notes and file size, asks before downloading, verifies the EXE with SHA-256, and keeps a rollback copy. The setup installer is for first install, repair, or choosing install options.

Automatic checks only notify about an update. DailyFit asks before downloading or installing it. The download can be cancelled; the checksum and release version are validated; the running EXE is copied aside and restored if the replacement does not start.

## Tests and build checks

Run the offline tests and syntax checks on Windows with:

```powershell
py -m py_compile dailyfit.py dailyfit_storage.py dailyfit_study.py dailyfit_advanced.py
py -m unittest discover -s tests -v
```

GitHub Actions runs these checks on pushes and pull requests, builds the EXE and installer, and smoke-tests both using the no-window `--self-test` mode.

