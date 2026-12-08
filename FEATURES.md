# DailyFit v0.3 feature checklist

This is the 50-feature scope approved for the current local draft. The English/Nepali switch currently translates navigation and selected labels; some longer help text remains English.

1. Free per-user Windows setup installer and uninstaller.
2. Start menu shortcut and an optional desktop shortcut.
3. Choose the install folder without administrator access.
4. Install upgrades over the app while keeping personal records; uninstall asks whether to keep or delete them.
5. Single running app instance, close-to-tray behavior, and tray Open/Quit commands.
6. Supplied logo for the app, window, installer, and notification-area icon.
7. Refreshed desktop layout with dark panels, clear navigation, and larger page headings.
8. Purple, ocean, light, and automatic day/night themes.
9. Custom accent color picker.
10. Show or hide dashboard cards.
11. Reorder dashboard cards by dragging their names in Settings.
12. Choose the page opened at startup.
13. Compact, comfortable, and spacious layouts.
14. Adjustable text scale and high-contrast mode.
15. English/Nepali navigation and selected labels.
16. Gregorian, Bikram Sambat, or combined date display.
17. Ctrl+K quick page actions.
18. Current timetable activity with session progress.
19. Next activity and time-until-start countdown.
20. Spoken activity-name and sound alert before a scheduled start.
21. Choose the alert lead time and preview the configured alert.
22. Adjust local Windows voice speed/volume and choose a WAV ringtone.
23. Timetable activity durations with current-session progress bar.
24. Separate timetable overrides for each weekday.
25. Suggested school, home, weekend, and holiday plans.
26. Ctrl+drag timetable lines to reorder activities.
27. Activity colors, tags, and per-activity ready-alert choices.
28. Timetable CSV import and export.
29. Activity reminders, quiet hours, and per-item ready-alert controls.
30. Add, edit, or remove school closures and one-day schedule changes.
31. Water counter starts with 300 mL per glass.
32. Change water-glass size and use plus/minus quick-add controls.
33. Undo the last counter adjustment.
34. Create personal counters with their own units and icons.
35. Set daily goals and see progress for each counter.
36. History by chosen date, trailing 7 days, month-to-date, and all saved time.
37. Fourteen-day counter trend chart.
38. Counter best-day and current-streak summary.
39. Export counter history to CSV.
40. Water goal tracking and optional local water reminders.
41. Adjustable study timer with saved focus sessions.
42. Adjustable rest timer with an end sound.
43. Today, 7-day, and month-to-date study-time summaries.
44. Daily/weekly recurring tasks and built-in task templates.
45. Task subtasks, priority, due dates, tags, search, status filters, and archive.
46. Exam countdowns for tasks categorized as exams.
47. Recurring calendar events with reminders.
48. Offline BS Patro data bundled into the Windows build.
49. Searchable, tagged notes with Markdown shortcuts, archive, duplicate, and Markdown/text export.
50. Automatic daily backups, backup-folder choice, manual export/restore, and restore preview.

## Roadmap additions

These additions build on the 50 existing features above. Exercise and taekwondo are not included in the suggested timetable; existing saved plans are kept during migrations.

51. Study workspace for subject names, chapter checklists, and completion status.
52. Exam-date and marks tracker with score validation.
53. Chapter completion and marks summaries by subject.
54. Study-time summaries for today, the last 7 days, and the current month.
55. Focus sessions can be tagged with an optional subject and kept in local history.
56. Focus timer quick presets for 15, 25, 45, and 60 minutes.
57. Color-coded saved calendar events.
58. Duplicate a saved calendar event to another date.
59. Export personal calendar events as CSV.
60. Note templates for study notes, a daily journal, and weekly reflection.
61. Collapsible navigation sidebar.
62. Search across settings labels and jump to the matching control.
63. Search tasks, notes, events, chapters, and exams from quick actions.
64. Ctrl+1 through Ctrl+9 page shortcuts.
65. Automatic theme follows the Windows light/dark app preference where available.
66. Built-in help page with local data and keyboard shortcut guidance.
67. Export a diagnostic report containing app/build state and record counts, without note text or task titles.
68. Atomic local JSON writes using a same-folder temporary file and replace.
69. Invalid saved fields are isolated in a recovery area instead of being loaded into controls.
70. Corrupted data files are kept as timestamped copies; DailyFit tries the latest valid local backup.
71. A safety copy is required before a schema migration or user-requested backup restore.
72. New suggested schedules do not include exercise activities; existing user schedules are not rewritten.
73. Update installs always require confirmation, including checks started in the background.
74. Update downloads show progress and can be cancelled.
75. Updater validates semantic version tags and restricts downloads to approved GitHub HTTPS asset hosts.
76. Updater retains the previous EXE until the new version has stayed open, then rolls back on startup failure.
77. New CI workflow runs syntax checks and offline unit tests on pull requests and pushes.
78. CI builds the one-file Windows EXE and compiles the NSIS setup installer.
79. CI smoke-tests the EXE and installer in a temporary Windows runner folder.
80. Release workflow validates version tags and required assets before producing a release build.
81. README build instructions point to the actual repository root for NSIS.

82. Ctrl+1 through Ctrl+9 can be assigned to pages or disabled in Settings.
83. Settings reports the count, file, time, and folder of the newest local backup.
84. An optional always-on-top compact study window shows today's minutes and chapter progress.
85. Timetable activities can be linked to a subject and listed in the Study workspace.
86. Subject chapter completion is charted with a lightweight built-in canvas.
87. A failed backup restore leaves the current in-memory data loaded.
88. A roadmap crosswalk documents all 100 requested ideas, including existing features and scope limits.

See [ROADMAP-100.md](ROADMAP-100.md) for the status of each original roadmap item. Existing items such as calendar navigation, recurring tasks, event search, note tags, pinning, backups, themes, dashboard cards, and keyboard navigation remain implemented by their existing controls.
