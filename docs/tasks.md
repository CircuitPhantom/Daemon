# Scheduled tasks, routines and jobs

## Scheduled tasks
A task is a prompt that Daemon runs on a schedule with its own tool list, and reports on Signal. Examples: a morning news summary, a weekly disk check, "is my website up".

Create them in the dashboard (Tasks drawer) or edit `tasks.yaml` by hand (the server picks changes up automatically):
```yaml
- name: Morning news
  prompt: Search the web for the three most important technology news today and summarize them in 4 sentences.
  cron: "30 7 * * 1-5"          # minute hour day month weekday: 07:30 on weekdays
  tools: [web_search, fetch_url]
  notify: always                 # always | unless_quiet | off
  enabled: true
```
- `cron` is the standard 5-field format (lists, ranges, steps, month/day names, `@daily`, `@hourly`...). Times use `notify.timezone`.
- The result is stored in `runs/` and sent to you on [Signal](signal.md) (long ones as a file).
- If the answer ends with `[CALL]`, Daemon also rings you ([phone calls](phone-calls.md)). `[QUIET]` means "nothing to report, stay silent".
- Tasks never get tools that need your approval (`execute_command`, `write_file`, `computer`...) and never use the chat memory.

- Limits: `limits.task_rounds` (6), `limits.task_timeout` (300 s, three times that with `ws_run` or `browser`). A task missed while the server was off runs at start if it is at most `limits.task_catchup_hours` (6) late.

### Ask Daemon about them, or let it change them
Daemon knows its own tasks, what they found, what it is working on, what it sent you by itself and which of its features are on. Ask: "what did
the news task find?", "why did you write to me at 8?", "can you call me, and where do I switch that on?". It looks it up in the running
program (`about_yourself`, always there) instead of guessing.

With `scheduled_task` on (Settings > Tools) it also makes and changes tasks: "every weekday at 7 look up the weather", "move the news to 9:30",
"run it now", "switch it off". "Undo" takes that back. A task it makes gets only reading tools (web search, pages, calendar...); add others in Tasks.

It also knows what is built in and runs without a task (morning plan, evening summary, health check with disk and backup, weekly memory check), so it
does not offer those as new ideas. "Switch the evening summary on, at 21:00" works too, with the same tool.

## Background jobs
`/job compare the three best USB-C hubs under 30 USD` on Signal (or "research this and tell me later" in chat) starts a longer task in the background. Details in [FEATURES.md](../FEATURES.md#2-background-jobs).

## Reminders and the morning plan
- "Remind me at 18:00 to call mom" > `remind_me`; you get a Signal message at that time. "Every Tuesday at 18:00" repeats it.
- **Until done**: "keep reminding me to take the pills until I do it". It comes again every 10 minutes, at most 6 times, and the third time the phone rings if [calls](phone-calls.md) are set up. Answer `done`, or `30 min` for later, say it in a chat, or press Done in the Tasks drawer. Times: `care.nag_minutes`, `nag_times`, `nag_call`.
- **Evening summary** (off by default, `care.evening`, Settings > Automation): on Signal, and as a call if you like, what was today, what is still open and what tomorrow brings.
- When Signal does not work, a reminder is tried again for a day, and after 2 minutes your phone rings if [calls](phone-calls.md) are set up (`notify.twilio_fallback: false` turns that off).
- **Calendar** events (dashboard or by asking) can send a daily plan at `calendar.briefing_time`, optionally with a phone call that reads it aloud.
- **Speaks up by itself** (off by default): notices what does not fit together in your plans and tells you at a good moment. See [ideas.md](ideas.md).
- **Care** (`care:` in `config.yaml`, Settings > Automation): Signal alerts when the disk is nearly full, the backup is old, Tailscale or the laptop agent is down, plus a weekly check for duplicate or very old memories.
