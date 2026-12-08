# DailyFit roadmap: 100-item implementation crosswalk

This list tracks the 100 ideas from the original DailyFit roadmap against the repository implementation. “Already present” means the feature was in the app before this branch; it is counted because the request was to build the roadmap without duplicating working features. “Updated” means this branch changed or extended it. “Limited” and “Deferred” are called out plainly.

## Updates

1. **Ask permission before an automatic update — Updated.** Every update install asks first, including background checks.
2. **Keep the previous EXE — Updated.** The updater saves the installed EXE beside the app before replacing it.
3. **Restore after a failed update — Updated.** The updater reopens the previous EXE if the new process exits during its startup check.
4. **Explain update failures — Updated.** Download errors are shown; replacement failures are saved for the next launch.
5. **Show download progress — Updated.** The updater shows bytes and a progress bar when the server provides a size.
6. **Cancel downloads — Updated.** The download dialog can cancel and remove the partial file.
7. **Validate release versions — Updated.** Release tags are checked before generated build files are written.
8. **Fix README build path — Updated.** The NSIS command now points to the repository root script.
9. **Run release tests — Updated.** CI runs syntax and offline unit checks before its Windows build; release workflow repeats them.
10. **Smoke-test installer launch — Updated.** Windows CI installs silently into a temporary directory and runs the installed EXE self-test.
11. **Check required assets — Updated.** CI and release workflow verify the icon, image, notices, licenses, and installer script.
12. **Validate saved data — Updated.** Known fields are type-checked; invalid record values are kept in a recovery area.
13. **Recover a corrupt data file — Updated.** DailyFit preserves the unreadable file and attempts to recover the newest valid local backup.
14. **Back up before migration — Updated.** A byte-for-byte safety copy is made before a schema upgrade.
15. **Avoid incomplete saves — Updated.** JSON is flushed to a same-folder temporary file and atomically replaced.
16. **Handle missing dependencies — Already present.** The Nepali calendar degrades to Gregorian dates if its optional modules are unavailable; CI checks build dependencies.
17. **Respect quiet hours — Already present.** Reminder delivery checks the saved local quiet-hours window.
18. **Diagnose tray startup errors — Updated.** Tk callback errors are written to a local error log.
19. **Improve single-instance detection — Already present.** The app uses a Windows mutex and attempts to restore the existing window.
20. **Handle offline update checks — Already present.** Network errors are caught and shown only for manual checks.
21. **Handle calendar dates outside Patro data — Already present.** BS/AD conversion remains available while tithi and event details are omitted.
22. **Validate CSV before changing a timetable — Already present.** Parsed rows are checked before the editor is changed.
23. **Validate backup restoration — Updated.** Restores are previewed, merged against defaults, safety-copied, and rolled back in memory if saving fails.
24. **Keep user data on uninstall — Already present.** The installer asks whether to keep the separate per-user data directory.
25. **Add a diagnostic report — Updated.** The local report includes app state and record counts, while omitting note bodies and task titles.

## Upgrades

26. **Redesign dashboard — Already present.** The dashboard uses configurable summary cards and timetable views.
27. **Collapsible sidebar — Updated.** The sidebar can be collapsed and the preference is saved.
28. **Consistent spacing and typography — Already present.** Shared card, label, and button helpers provide common spacing and fonts.
29. **High-DPI scaling — Already present.** Tk scaling and text scale settings are bounded and configurable.
30. **Keyboard navigation — Already present.** Navigation controls take focus; calendar movement and note formatting have keyboard bindings.
31. **Customizable shortcuts — Updated.** Settings maps Ctrl+1 through Ctrl+9 to selected pages or disables a shortcut.
32. **Command palette — Updated.** Ctrl+K opens quick actions, record search, and common add actions.
33. **Light theme — Already present.**
34. **Dark theme — Already present.**
35. **System theme — Updated.** Auto follows the Windows app-theme preference when available, with a time-based fallback.
36. **Nepali translations — Limited.** Navigation and selected controls are translated; some longer help and settings copy is still English.
37. **English/Nepali date formats — Already present.** Gregorian, BS, and combined dates are available.
38. **Empty-state messages — Already present.** Empty task, note, event, and study views show guidance.
39. **Timetable editing — Already present.** The timetable editor validates time, activity, duration, and duplicate start times.
40. **Drag timetable reordering — Already present.** Ctrl+drag and move controls are available.
41. **Task filters and sorting — Already present.** Tasks have search and status filters; due dates and priorities are shown.
42. **Habit-history visualization — Already present.** History, streak, and weekly summary views are available.
43. **Calendar navigation — Already present.** Month, week, and day navigation and keyboard movement are available.
44. **Notes editor — Already present.** Notes have searchable metadata, editing, archive, duplicate, pin, and formatting controls.
45. **Search across records — Updated.** Ctrl+K search covers tasks, notes, events, chapters, and exams.
46. **Current-period dashboard — Already present.** Current and next timetable periods update locally.
47. **Reminder settings — Already present.** Reminder enablement, lead time, quiet hours, voice, and optional prompts can be configured.
48. **Sound selection — Already present.** A WAV file can be selected and previewed.
49. **Counter charts — Already present.** Counter trend and history summaries are included.
50. **Backup status — Updated.** Settings shows local backup count, latest file, timestamp, and folder.
51. **Search settings — Updated.** Settings search finds visible labels and scrolls to the matching control.
52. **First-run onboarding — Already present.** The welcome card opens a quick setup guide.
53. **Keyboard-only accessibility — Already present.** Buttons, entries, trees, and calendar controls use standard Tk focus and keyboard behavior.
54. **Adjustable text size — Already present.** Small, normal, and large settings are saved.
55. **Reduced-motion setting — Not applicable to current UI.** DailyFit has no animated page transitions; adding a toggle would not change how it behaves.
56. **Improve startup speed — Partially covered.** Tray, reminders, updates, calendar refresh, and backup are scheduled after the window opens; no startup benchmark was captured in this environment.
57. **Reduce idle memory — Not independently verified.** The app builds one page at a time instead of retaining a stack of hidden pages, but no memory profile was captured.
58. **Keep long tasks responsive — Already present.** Update downloads and calendar refresh run in background threads and report back to Tk.
59. **Show loading state — Updated.** Calendar and updater display loading/progress states.
60. **Polished installer — Already present.** NSIS setup offers install location, optional shortcut, per-user install, upgrade, and data-retention choice.

## New features

61. **Exam countdown — Updated.** The dashboard shows the next due dates for open exam/test tasks.
62. **Subject timetable — Updated.** Timetable activities can be tagged with a study subject and shown in the Study workspace.
63. **Daily revision checklist — Already present.** Tasks and daily goals provide a local checklist.
64. **Chapter completion tracker — Updated.** Subjects have chapter records with complete/reopen actions and totals.
65. **Exam marks tracker — Updated.** Marks accept decimals and reject impossible scores or invalid dates.
66. **Subject progress chart — Updated.** Study displays a lightweight chapter-completion bar chart without a plotting dependency.
67. **Study-session history — Updated.** Focus sessions keep date, duration, and optional subject labels.
68. **Focus timer presets — Updated.** Presets are 15, 25, 45, and 60 minutes.
69. **Weekly study summary — Updated.** Last-seven-day minutes are shown.
70. **Monthly study report — Updated.** Current-month study minutes and subject totals are shown.
71. **Timetable templates — Already present.** Suggested school, home, weekend, and holiday routines can be copied and edited.
72. **School holiday calendar — Already present.** Bundled Patro data and local school closures are shown offline.
73. **Exam schedule planner — Already present.** Exam tasks and events can be scheduled with dates.
74. **Homework due reminders — Already present.** Tasks accept due dates and reminders.
75. **Assignment priority — Already present.** Tasks support priority levels.
76. **Recurring study tasks — Already present.** Tasks can repeat on selected schedules.
77. **Daily study goals — Already present.** Daily goal list supports user-entered study goals.
78. **Weekly revision goals — Already present.** Weekly goals can be tracked.
79. **Custom dashboard widgets — Already present.** Dashboard cards can be hidden and reordered.
80. **Custom accent color — Already present.** Settings can choose an accent color.
81. **Calendar event colors — Updated.** Saved personal events can use chosen colors.
82. **Calendar event search — Already present.** Saved and currently loaded Patro events can be searched.
83. **Duplicate calendar event — Updated.** A personal event can be copied to another date.
84. **Export calendar events — Updated.** Personal events can be exported as CSV.
85. **Study-plan import/export — Already present.** Timetables support validated CSV/text import and CSV export.
86. **Note folders — Covered by categories.** Categories organize notes without duplicating a separate folder tree.
87. **Note templates — Updated.** Study, daily journal, and weekly reflection templates are available.
88. **Search notes by tag — Already present.** The note search covers tags and categories.
89. **Pin notes — Already present.** Notes can be pinned and sorted to the top.
90. **PDF note export — Deferred.** DailyFit exports Unicode Markdown/text. A reliable Unicode PDF engine would add a large dependency or require a Windows-specific print setup, which conflicts with the lightweight/offline scope.
91. **Daily journal — Updated.** A journal template creates a dated note.
92. **Weekly reflection — Updated.** A reflection template creates a dated note with prompts.
93. **Custom counter units — Already present.** Personal counters have editable units and icons.
94. **Custom reminder schedules — Already present.** Reminder types, quiet times, and schedule alerts are configurable.
95. **Optional desktop widget — Updated.** Settings opens a small always-on-top study summary window; closing it saves its size and position.
96. **Compact dashboard — Already present.** Dashboard cards can be hidden and the navigation can be collapsed.
97. **Help center — Updated.** Built-in help covers features and shortcuts.
98. **First-run tutorial — Partially covered.** The app has a quick setup guide; it is a short guide rather than a multi-step interactive tour.
99. **Changelog viewer — Already present.** Release notes are shown after an update.
100. **Settings export/import — Already present.** Full JSON backup export and validated restore include settings and records.

The two scope exceptions are the reduced-motion toggle (there are no animated transitions to disable) and direct PDF export (kept out to avoid a heavy dependency). Performance claims are labeled where the branch did not capture a Windows benchmark or memory profile. The user should review the pull request and CI results before merging or publishing.
