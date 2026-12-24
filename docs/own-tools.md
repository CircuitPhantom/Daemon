# Tools Daemon makes, undo, and what you said you would do

## Own tools
Say "make yourself a tool that gives me the exchange rate". Daemon writes a small Python function, tries it out, and shows you the code and the result. Only after you approve does it become a tool (`my_exchange_rate`).

- Needs the [workspace](workspace.md) and the `make_tool` tool (Settings > Tools).
- The code runs in the workspace container only: internet, `/work`, and the files you sent to Daemon (read only). No keys, nothing else of the server, not your home network.
- What you approved is what runs. A changed version has to be approved again; until then the old one is used. Approved code is kept in `mytools.json`, out of the container's reach.
- Did not answer in time? It waits as a draft in Settings > Tools, where you can also read, switch off and delete them.
- Scheduled tasks and background jobs can use them too. Every tool costs some tokens in each message.
- Tools that need an API key are not possible: the container gets none.

## Undo
Say "undo that", or press **Undo** next to what Daemon did. It works for the calendar, reminders, inbox, memory, triggers, own tools, files written with `write_file`, and background jobs (they are cancelled).

- "Undo that" takes back everything the last answer changed. Name something ("undo the dentist") for an older one, or ask what can be undone.
- What has changed again since is left alone, and Daemon says so.
- A sent message, a call, a command or a click on a website cannot be undone.
- Only what Daemon did, not what you change on the dashboard. The last 40 actions are kept for 3 days (`undo.json`).
- By voice or text it needs the `undo` tool; the button always works.

## What you said you would do
"I'll check the antenna tomorrow": on that evening Daemon asks once whether you did, on Signal or in the call when you are in one. The list is in the Tasks drawer.

- Only messages that sound like a plan are checked, with one small extra request to `llm.summary_model` (at most 40 a day).
- No day said: it asks after two days. Said after the asking time: the next evening. More than 3 days late (server off): not at all.
- Not when Daemon already set a reminder or a calendar entry for it.

```yaml
care:
  promises: true
  promise_time: "19:30"
```
