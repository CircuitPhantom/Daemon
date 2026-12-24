# Event triggers

Scheduled tasks go by the clock, triggers by what happens. Make them in the dashboard under Tasks > Event triggers, or ask: "tell me when the price on this page goes below 500", "watch the issues of CircuitPhantom/Daemon".

| When | Notes |
|---|---|
| A web page changes / words appear / words disappear | "Only lines with these words" keeps clocks and counters on the page from triggering it. Pages that need a login or build themselves with JavaScript cannot be read |
| A number on a page goes below / above a value, or changes by some percent | "Text right before the number" picks the right one |
| A new entry in an RSS or Atom feed | |
| A new issue, pull request, release or commit on GitHub | `triggers.github_token` for private repositories |
| A webhook | A secret address that anything can POST to |
| A new file in the Daemon folder | |
| The laptop comes online / goes offline | |

Then Daemon sends a message, rings your phone, or starts a background job with your instructions. A job that finds nothing worth telling stays quiet.

## Webhooks
```bash
curl -X POST https://<dashboard>/hook/<id>/<secret> -d "backup finished"
```
This works for devices in your tailnet. For services on the internet switch on `triggers.public_hooks`: the address then also answers on the public port of the [phone calls](phone-calls.md). Whoever knows the address can trigger it: delete the trigger to make it useless.

## Safety
What happened is text written by strangers, and it may try to give the model orders. A job started by a trigger therefore gets either web tools or tools that read your files, calendar and memory, never both, and no MCP tools. `triggers.max_per_hour` (30) stops a trigger that runs wild.
