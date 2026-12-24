# Daemon speaks up by itself

Daemon can look at your calendar, reminders, plans, memory, your own messages of the last three days and the weather **together**, and
notice what you would miss when you see them apart: "The evening before the exam you are at the match. Start studying tomorrow?"

Off by default. In **Tasks > What Daemon noticed by itself**:

1. **Try it as a list**: nothing is sent. You see what it would have told you, when and where. Mark what is useful.
2. **Start telling me** when you like what you see.

## When and where it speaks
There is no daily limit. It waits for the right moment instead:

| You are | It |
|---|---|
| in a call | says it at a pause |
| using the dashboard, not typing | shows it above the message field |
| talking with it right now | waits until you are done |
| in something your calendar shows with a start and an end | waits until it is over |
| somewhere else | writes on Signal |
| asleep (quiet hours, 22:30 to 08:00) | waits until the morning |

After a message you have not reacted to, the next one waits. Only what is lost within two hours skips the waiting, never the quiet hours.

## What it may do
- Each message shows the facts it rests on. An idea without real facts is thrown away.
- A reminder or a calendar entry it may make by itself: it tells you, and "undo" takes it back. Everything else it asks. Off: `care.ideas_act: false`.
- "Not useful" (or saying so in a chat) raises the bar for that kind of message; three times in a row and that kind stops for a month.
- It never reads web pages, files or other people's messages for this.

It asks the model only when something changed, at most every half hour and 40 times a day (model: `llm.tasks_model`).
Settings > Automation, or `care.ideas` (`off`, `watch`, `on`), `ideas_act`, `ideas_quiet_time`, `ideas_morning_time`.
